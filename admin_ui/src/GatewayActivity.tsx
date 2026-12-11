import { useState } from 'react'
import { Button, Dialog, DialogActions, DialogContent, DialogTitle, Stack, Tab, Tabs, Typography } from '@mui/material'
import { useNavigate, useSearchParams } from 'react-router'
import { tx } from './i18n'
import { managerPageSx } from './adminLayout'
import { Analytics } from './activity/Analytics'
import { Executions } from './activity/Executions'
import { Calls } from './activity/Calls'
import { changeScope, defaultAnalytics, defaultCalls, defaultExecutions, defaultScope, validCorrelation } from './activity/model'
import type { AnalyticsSelection, CallSelection, ExecutionsSelection, FixedScope, Scope, View } from './activity/model'
import type { AnalyticsRow } from './activity/contracts'
export type ActivityScope = FixedScope

type Navigation = { view:View; scope:Scope; analytics:AnalyticsSelection; executions:ExecutionsSelection; calls:CallSelection }
const resetPages = (state:Navigation, scope:Scope):Navigation => ({...state,scope,analytics:{...state.analytics,offset:0},executions:{...state.executions,offset:0,detailOffset:0},calls:{...state.calls,offset:0}})
export function ActivityPage() {
  const [search] = useSearchParams()
  const [state,setState]=useState<Navigation>(()=>{
    const source=search.get('source_id')||'',tool=search.get('tool_id')||'',hours=Number(search.get('hours')||24)
    const correlation=search.get('correlation_id')||'', detail=Boolean(correlation&&validCorrelation(correlation))
    return {view:detail?'executions':'analytics',scope:{...defaultScope(),source_id:source,tool_id:tool,profile:search.get('profile')||'',hours:[1,24,168,720].includes(hours)?hours:24},analytics:defaultAnalytics,executions:{...defaultExecutions,correlation_id:detail?correlation:''},calls:defaultCalls()}
  })
  const [history,setHistory]=useState<Navigation[]>([])
  const {view,scope,analytics,executions,calls}=state
  const onScope=(patch:Partial<Scope>)=>setState(s=>resetPages(s,changeScope(s.scope,patch)))
  const onReset=()=>setState(s=>({...resetPages(s,defaultScope()),calls:defaultCalls()}))
  const drill=(next:Navigation)=>{setHistory(h=>[...h,state]);setState(next)}
  const back=()=>{if(history.length){setState(history[history.length-1]);setHistory(h=>h.slice(0,-1))}else setState(s=>({...s,view:'executions',executions:{...s.executions,correlation_id:'',detailOffset:0}}))}
  const openExecution=(correlation_id:string)=>drill({...state,view:'executions',executions:{...executions,correlation_id,detailOffset:0}})
  const openCalls=(row?:AnalyticsRow,status:CallSelection['status']='')=>{
    const nextScope=row?{...scope,source_id:row.source_id,tool_id:analytics.grouping==='tool'?row.group_id:scope.tool_id}:scope
    drill({...resetPages(state,nextScope),view:'calls',calls:{status,correlation_id:'',offset:0}})
  }
  return <Stack spacing={1.5} sx={managerPageSx}>
    <Stack direction={{xs:'column',sm:'row'}} alignItems={{xs:'stretch',sm:'center'}} gap={{xs:0.5,sm:2}} sx={{minWidth:0}}>
      <Typography variant="h5" fontWeight={750}>{tx('Activity')}</Typography>
      <Tabs sx={{minHeight:36,minWidth:0,'& .MuiTab-root':{minHeight:36,minWidth:0,px:1.5,py:0.75,textTransform:'none'}}} value={view} variant="scrollable" scrollButtons="auto" aria-label={tx('Activity views')} onChange={(_,value:View)=>{setHistory([]);setState(s=>({...s,view:value,executions:{...s.executions,correlation_id:'',detailOffset:0}}))}}>
      <Tab value="analytics" label={tx('Analytics')}/><Tab value="executions" label={tx('Executions')}/><Tab value="calls" label={tx('Calls')}/>
      </Tabs>
    </Stack>
    {history.length>0&&!(view==='executions'&&executions.correlation_id)&&<Button size="small" sx={{alignSelf:'flex-start'}} onClick={back}>{tx('Back')}</Button>}
    {view==='analytics'&&<Analytics scope={scope} selection={analytics} onScope={onScope} onReset={onReset} onSelection={value=>setState(s=>({...s,analytics:value}))} onCalls={openCalls}/>}
    {view==='executions'&&<Executions scope={scope} selection={executions} onScope={onScope} onReset={onReset} onSelection={value=>setState(s=>({...s,executions:value}))} onOpen={openExecution} onCalls={correlation_id=>drill({...state,view:'calls',calls:{status:'',correlation_id,offset:0}})} onBack={back}/>}
    {view==='calls'&&<Calls scope={scope} selection={calls} onScope={onScope} onReset={onReset} onSelection={value=>setState(s=>({...s,calls:value}))} onExecution={openExecution}/>}
  </Stack>
}

export function ActivityPanel({ scope:fixed = {}, onNavigate }: { scope?:ActivityScope; onNavigate?:()=>void }) {
  const navigate=useNavigate()
  const [scope,setScope]=useState(()=>defaultScope(fixed))
  const [selection,setSelection]=useState(()=>defaultCalls(fixed))
  const open=(correlation_id?:string)=>{
    const params=new URLSearchParams()
    for(const [key,value] of Object.entries(scope)) if(value!=='') params.set(key,String(value))
    if(correlation_id) params.set('correlation_id',correlation_id)
    onNavigate?.();navigate('/activity?'+params.toString())
  }
  return <Stack spacing={1.5} sx={{minWidth:0}}>
    {!fixed.task_id&&<Button size="small" sx={{alignSelf:'flex-start'}} onClick={()=>open()}>{tx('Open Analytics')}</Button>}
    <Calls scope={scope} fixed={fixed} selection={selection} onScope={patch=>{setScope(s=>changeScope(s,patch,fixed));setSelection(s=>({...s,offset:0}))}} onReset={()=>{setScope(defaultScope(fixed));setSelection(defaultCalls(fixed))}} onSelection={setSelection} onExecution={id=>open(id)}/>
  </Stack>
}
export function ActivityDialog({ scope,onClose }: { scope:ActivityScope;onClose:()=>void }) {
  return <Dialog open onClose={onClose} fullWidth maxWidth="lg" sx={{'& .MuiDialog-paper':{m:{xs:1,sm:4},width:{xs:'calc(100% - 16px)',sm:'calc(100% - 64px)'}}}}>
    <DialogTitle sx={{overflowWrap:'anywhere'}}>{tx('Activity')} · {scope.task_id||scope.tool_id||scope.source_id}</DialogTitle>
    <DialogContent dividers sx={{px:{xs:1.5,sm:2},py:1.5}}><ActivityPanel key={JSON.stringify(scope)} scope={scope} onNavigate={onClose}/></DialogContent>
    <DialogActions><Button onClick={onClose}>{tx('Close')}</Button></DialogActions>
  </Dialog>
}
