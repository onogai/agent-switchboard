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
// Representative visual fixture: four actual observations, two tagged.
const visualCalls=[
  {...call,duration_ms:300},
  {...call,id:2,started_at:'2026-12-11T07:00:00+00:00',tool_id:'fixture/read',profile:'interactive',duration_ms:100,status:'success',error_kind:null,response_bytes:100},
  {...call,id:3,started_at:'2026-12-11T04:00:00+00:00',tool_id:'fixture/list',duration_ms:50,status:'success',error_kind:null,response_bytes:200,correlation_id:null},
  {...call,id:4,started_at:'2026-12-10T21:00:00+00:00',tool_id:'fixture/check',duration_ms:50,status:'cancelled',error_kind:null,response_bytes:null,correlation_id:null},
]
const visualBounds={start:'2026-12-10T10:15:00+00:00',end:'2026-12-11T10:15:00+00:00'}
const fixtureEnd=Date.parse(visualBounds.end)
const matches=(q,rows=visualCalls)=>rows.filter(c=>
  Date.parse(c.started_at)>=fixtureEnd-Number(q.hours||24)*3600000&&Date.parse(c.started_at)<fixtureEnd&&
  ['source_id','tool_id','profile','status','correlation_id'].every(key=>!q[key]||c[key]===q[key]))
function summarize(rows){
  const n=rows.length,known=rows.filter(c=>c.response_bytes!==null)
  const count=status=>rows.filter(c=>c.status===status).length
  const total=known.length?known.reduce((sum,c)=>sum+c.response_bytes,0):null
  return {observed_calls:n,success_calls:count('success'),error_calls:count('error'),cancelled_calls:count('cancelled'),
    unknown_outcome_calls:n-count('success')-count('error')-count('cancelled'),
    error_rate:n?count('error')/n:null,avg_duration_ms:n?rows.reduce((sum,c)=>sum+c.duration_ms,0)/n:null,
    known_response_calls:known.length,avg_response_bytes:known.length?total/known.length:null,total_response_bytes:total}
}
function errorBreakdown(rows){
  const result={}
  for(const c of rows.filter(c=>c.status==='error'))result[c.error_kind||'unknown']=(result[c.error_kind||'unknown']||0)+1
  return result
}
function pageRows(rows,offset,limit=50){
  return {total:rows.length,rows:rows.slice(offset,offset+limit),next_offset:offset+limit<rows.length?offset+limit:null}
}
const visualSeries=Array.from({length:25},(_,i)=>{
  const left=Date.parse('2026-12-10T10:00:00+00:00')+i*3600000,right=left+3600000
  const matching=visualCalls.filter(c=>Date.parse(c.started_at)>=left&&Date.parse(c.started_at)<right)
  return {bucket:left/1000,start:new Date(Math.max(left,Date.parse(visualBounds.start))).toISOString(),
    end:new Date(Math.min(right,Date.parse(visualBounds.end))).toISOString(),partial:i===0||i===24,
    observed_calls:matching.length,success_calls:matching.filter(c=>c.status==='success').length,
    error_calls:matching.filter(c=>c.status==='error').length,cancelled_calls:matching.filter(c=>c.status==='cancelled').length,unknown_outcome_calls:0}
})
// A separate 52-source scenario exercises a genuine 50-row page and Back.
const pagingRows=Array.from({length:50},(_,i)=>{
  const id='alpha-'+String(i).padStart(2,'0')
  return {...empty,group_id:id,source_id:id,observed_calls:1,error_calls:1,error_rate:1,avg_duration_ms:10,p95_duration_ms:10}
})
const pagingLabels=Object.fromEntries(pagingRows.map(r=>[r.source_id,'Fixture '+r.source_id]))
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
      if(path==='/gateway/profiles')return respond({profiles:[profile,{...profile,id:'interactive',label:'Interactive'}]})
      if(path==='/gateway/tools')return respond({tools:[gatewayTool]})
      if(path==='/gateway/activity/sources')return respond({sources:[{source_id:'fixture',calls_today:4,errors_today:2,request_bytes_today:48,response_bytes_today:300,last_call_at:at,last_status:'error',last_error_kind:'timeout'}]})
      if(path==='/gateway/audit')return respond({events:[]})
      if(!path.startsWith('/gateway/activity/'))return respond({error:'Unexpected fixture request '+path},404)
      seen.push({path,q})
      if(fixtureMode==='error')return respond({error:'Activity observations are unavailable'},503)
      if(fixtureMode==='loading')await sleep(500)
      const isEmpty=fixtureMode==='empty',paging=fixtureMode==='pagination',offset=Number(q.offset||0)
      const common={total:isEmpty?0:2,offset,limit:50,next_offset:null,offset_capped:false,bounds:{...visualBounds,start:new Date(fixtureEnd-Number(q.hours||24)*3600000).toISOString()},filters:{source_id:['fixture'],tool_id:visualCalls.map(c=>c.tool_id),profile:['interactive','unattended']},truncated_filters:[],source_labels:{fixture:'Fixture MCP',unused:'Unused MCP'},profile_labels:{unattended:'Unattended',interactive:'Interactive'},tool_labels:{[tool]:'Fixture search'}}
      const matching=isEmpty?[]:matches(q)
      if(paging&&path.endsWith('/analytics')){
        const rows=[...pagingRows,{...metrics,group_id:'fixture',source_id:'fixture',p95_duration_ms:300},{...empty,group_id:'unused',source_id:'unused',p95_duration_ms:null}]
        return respond({...common,total:52,next_offset:offset===0?50:null,source_labels:{...common.source_labels,...pagingLabels},
          summary:{...metrics,observed_calls:54,error_calls:51,error_rate:51/54,avg_duration_ms:1000/54},
          error_breakdown:{timeout:51},series:visualSeries.map((b,i)=>i===1?{...b,observed_calls:50,error_calls:50}:b),
          rows:rows.slice(offset,offset+50)})
      }
      if(path.endsWith('/analytics')){
        const grouped=q.grouping==='tool'?Array.from(new Set(matching.map(c=>c.tool_id))):q.source_id?[q.source_id]:['fixture','unused']
        const rows=isEmpty?[]:grouped.map(id=>{
          const calls=matching.filter(c=>q.grouping==='tool'?c.tool_id===id:c.source_id===id)
          const durations=calls.map(c=>c.duration_ms).sort((a,b)=>a-b)
          return {...summarize(calls),group_id:id,source_id:q.grouping==='tool'?id.split('/')[0]:id,p95_duration_ms:durations.length?durations[Math.ceil(.95*durations.length)-1]:null}
        })
        const series=visualSeries.map(b=>{const counts=summarize(matching.filter(c=>Date.parse(c.started_at)>=Date.parse(b.start)&&Date.parse(c.started_at)<Date.parse(b.end)));return {...b,...counts}})
        return respond({...common,...pageRows(rows,offset),summary:summarize(matching),error_breakdown:errorBreakdown(matching),series})
      }
      if(path.endsWith('/executions')){
        const tagged=matching.filter(c=>c.correlation_id===tag)
        const times=tagged.map(c=>c.started_at).sort()
        const groups=tagged.length?[{...summarize(tagged),correlation_id:tag,first_started_at:times[0],last_started_at:times.at(-1),distinct_mcps:new Set(tagged.map(c=>c.source_id)).size}]:[]
        return respond({...common,...pageRows(groups,offset),coverage:{observed_calls:matching.length,tagged_observed_calls:tagged.length}})
      }
      if(path.endsWith('/calls')){
        const ordered=[...matching].sort((a,b)=>(a.started_at.localeCompare(b.started_at)||a.id-b.id)*(q.direction==='asc'?1:-1))
        return respond({...common,...pageRows(ordered,offset),summary:summarize(ordered),error_breakdown:errorBreakdown(ordered),correlation_sources:[...new Set(ordered.map(c=>c.source_id))]})
      }
      return respond({error:'Unexpected Activity fixture route'},404)
    })
    const tab=name=>page.getByRole('tab',{name,exact:true})
    const button=(name,root=page)=>root.getByRole('button',{name,exact:true})
    const waitRequest=(suffix,check)=>page.waitForRequest(req=>{const url=new URL(req.url());return url.pathname.endsWith(suffix)&&check(Object.fromEntries(url.searchParams))})
    const chooseFilter=async(label,option,root=page)=>{
      await root.getByRole('combobox',{name:label}).click()
      await page.getByRole('option',{name:option,exact:true}).click()
    }
    const assertCallRows=async(expected,root=page)=>{
      const rows=root.locator('table').first().locator('tbody tr')
      await root.locator('table').first().waitFor()
      await page.waitForFunction(({expected,scoped})=>{
        const target=scoped?document.querySelector('[role="dialog"]'):document
        const rows=[...target.querySelectorAll('table tbody tr')]
        return rows.length===expected.length&&rows.every((r,i)=>r.querySelector('button')?.textContent.trim()===expected[i])
      },{expected,scoped:root!==page})
      assert.equal(await rows.count(),expected.length)
    }
    await page.goto(base+'/admin/activity')
    await button('Fixture MCP').waitFor()
    assert.equal(await tab('Analytics').getAttribute('aria-selected'),'true')
    fixtureMode='pagination'
    const sortRequest=waitRequest('/activity/analytics',q=>q.sort==='error_rate'&&q.direction==='desc')
    await button('Error rate').focus();await page.keyboard.press('Enter');await sortRequest
    await button('Fixture alpha-00').waitFor()
    const nextRequest=waitRequest('/activity/analytics',q=>q.offset==='50');await button('Next').click();await nextRequest
    await button('Fixture MCP').waitFor()
    const callsRequest=waitRequest('/activity/calls',q=>q.source_id==='fixture'&&q.status==='error')
    await button('25%').click();await callsRequest
    await assertCallRows([tool])
    const filteredProfile=waitRequest('/activity/calls',q=>q.profile==='unattended'&&q.status==='error')
    await chooseFilter('Profile','Unattended · unattended');await filteredProfile
    await assertCallRows([tool])
    await button(tool).click();const dialog=page.getByRole('dialog').last()
    await dialog.getByText(tag,{exact:true}).waitFor()
    const groupRequest=waitRequest('/activity/calls',q=>q.correlation_id===tag&&q.direction==='asc'&&!q.status&&q.profile==='unattended')
    await button('Open correlated execution',dialog).click();await groupRequest
    await page.getByText('Ordered by call start, not execution sequence',{exact:false}).waitFor()
    await assertCallRows([tool])
    const clearRequest=waitRequest('/activity/calls',q=>q.correlation_id===tag&&q.direction==='asc'&&!q.profile&&!q.source_id&&!q.tool_id&&q.hours==='24')
    await button('Show all calls for this ID in period').click();await clearRequest
    await assertCallRows(['fixture/read',tool])
    const taggedCalls=waitRequest('/activity/calls',q=>q.correlation_id===tag&&q.direction==='desc'&&!q.profile)
    await button('Open in Calls').click();await taggedCalls
    await assertCallRows([tool,'fixture/read'])
    await button('Back').click();await button('Open in Calls').waitFor()
    await button('Back').click();await button(tool).waitFor()
    await button('Back').click();await button('Fixture MCP').waitFor()
    assert.equal(await tab('Analytics').getAttribute('aria-selected'),'true')
    // Check restored sort/page by the visible accessible state and page count.
    assert.equal(await page.getByRole('columnheader',{name:'Error rate'}).getAttribute('aria-sort'),'descending')
    assert.equal(await button('Previous').isEnabled(),true)
    // A rolling window can shrink while an operator is on a later page.
    fixtureMode='visual'
    await button('Refresh').click()
    await page.getByText('No rows on this page · 2 total',{exact:true}).waitFor()
    assert.equal(await page.getByText('0–50 / 2',{exact:true}).count(),0)
    await button('First page').click()
    await button('Fixture MCP').waitFor()
    await page.getByText('1–2 / 2',{exact:true}).waitFor()
    for(const width of [1920,1280,390]){
      await page.setViewportSize({width,height:900})
      for(const name of ['Analytics','Executions','Calls']){
        await tab(name).click()
        const table=page.locator('table').first()
        await table.waitFor()
        const surface=await table.evaluate(el=>{
          const frame=el.parentElement, root=getComputedStyle(document.documentElement)
          const rgb=hex=>'rgb('+[1,3,5].map(i=>parseInt(hex.slice(i,i+2),16)).join(', ')+')'
          const rect=frame.getBoundingClientRect()
          return {paper:frame.classList.contains('MuiPaper-root'),surface:getComputedStyle(frame).backgroundColor,
            expectedSurface:rgb(root.getPropertyValue('--sb-surface').trim()),radius:parseFloat(getComputedStyle(frame).borderRadius),
            header:getComputedStyle(el.querySelector('thead th')).backgroundColor,expectedHeader:rgb(root.getPropertyValue('--sb-hover').trim()),
            width:rect.width,left:rect.left,right:innerWidth-rect.right}
        })
        assert.ok(surface.paper&&surface.radius>0,`${name} must use an outlined Paper table`)
        assert.equal(surface.surface,surface.expectedSurface)
        assert.equal(surface.header,surface.expectedHeader)
        if(width===1920)assert.ok(surface.width<=1441&&Math.abs(surface.left-surface.right)<=2,'Activity must share the centered Gateway page width')
        assert.ok(await page.evaluate(()=>document.documentElement.scrollWidth<=innerWidth+1),`${name} ${mode} overflows at ${width}`)
        const period=page.getByRole('combobox',{name:'Period'});const box=await period.boundingBox();assert.ok(box&&box.x>=0&&box.x+box.width<=width+1)
        if(name==='Analytics'){
          await table.locator('tbody tr').filter({has:button('Fixture MCP')}).locator('td').first().locator('svg').first().waitFor()
          if(width>=1280){
            const grouping=await page.getByRole('combobox',{name:'Group by'}).boundingBox()
            const refresh=await button('Refresh').boundingBox()
            assert.ok(grouping&&refresh&&Math.abs(grouping.y-box.y)<12&&Math.abs(refresh.y-box.y)<12,'Analytics filters and actions must fit one desktop row')
          }
          const chart=page.getByRole('img',{name:'Activity over time; exact counts in table below'})
          const zero=await chart.locator('[data-observed-calls="0"]').first().boundingBox()
          const nonzero=await chart.locator('[data-observed-calls="1"]').first().boundingBox()
          assert.equal(await chart.locator('[data-observed-calls]').count(),25)
          assert.ok(zero&&nonzero&&zero.height<=2&&nonzero.height>zero.height*5,'Zero observations must not render as a full-height bar')
        }
        await page.screenshot({path:`activity-screenshots/fixture-${name.toLowerCase()}-${mode}-${width}.png`,fullPage:true,animations:'disabled'})
      }
    }
    await tab('Analytics').click();await button('Fixture MCP').waitFor()
    const cancellation=waitRequest('/activity/calls',q=>q.source_id==='fixture'&&q.status==='cancelled')
    await button('1 Cancelled').click();await cancellation
    await assertCallRows(['fixture/check'])
    const resetRequest=waitRequest('/activity/calls',q=>!q.status&&!q.source_id&&!q.tool_id&&!q.profile&&q.hours==='24')
    await button('Reset filters').click();await resetRequest
    await assertCallRows([tool,'fixture/read','fixture/list','fixture/check'])
    await button('Refresh').and(page.locator(':enabled')).waitFor()
    try {
      await Promise.all([
        waitRequest('/activity/calls',q=>q.hours==='1'&&!q.status),
        chooseFilter('Period','Last hour'),
      ])
    } catch (error) {
      console.error('Period selection failed; recent fixture requests:',seen.slice(-5))
      throw error
    }
    await page.getByText('No matching recorded calls in period.',{exact:true}).waitFor()
    await assertCallRows([])
    await button('Reset filters').click()
    await assertCallRows([tool,'fixture/read','fixture/list','fixture/check'])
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
    await assertCallRows([tool],toolScoped)
    assert.ok(await toolScoped.locator('table').first().evaluate(el=>el.parentElement.classList.contains('MuiPaper-root')),'Scoped calls use the same outlined table')
    const scopedPeriod=waitRequest('/activity/calls',q=>q.tool_id===tool&&q.source_id==='fixture'&&q.hours==='168')
    await chooseFilter('Period','Last 7 days',toolScoped);await scopedPeriod
    await assertCallRows([tool],toolScoped)
    const scopedProfile=waitRequest('/activity/calls',q=>q.tool_id===tool&&q.hours==='168'&&q.profile==='unattended')
    await chooseFilter('Profile','Unattended · unattended',toolScoped);await scopedProfile
    await assertCallRows([tool],toolScoped)
    const analyticsLink=waitRequest('/activity/analytics',q=>q.source_id==='fixture'&&q.tool_id===tool&&q.hours==='168'&&q.profile==='unattended')
    await button('Open Analytics',toolScoped).click();await analyticsLink
    await button('Fixture MCP').waitFor()
    assert.equal((await page.getByRole('combobox',{name:'Period'}).innerText()).trim(),'Last 7 days')
    assert.equal(await page.getByRole('dialog').count(),0)
    assert.ok(seen.some(r=>r.path.endsWith('/calls')&&r.q.tool_id===tool))
    assert.ok(seen.some(r=>r.path.endsWith('/calls')&&r.q.source_id==='fixture'))
    assert.deepEqual(errors,[])
    await page.setViewportSize({width:1920,height:900})
    await page.goto(base+'/admin/gateway')
    await button('Activity: fixture').waitFor()
    await page.screenshot({path:`activity-screenshots/fixture-gateway-${mode}-1920.png`,fullPage:true,animations:'disabled'})
    await page.close()
  }
  console.log('Activity fixture browser smoke passed')
} finally { await browser.close();server.kill() }
