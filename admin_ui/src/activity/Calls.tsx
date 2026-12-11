import { useState } from 'react'
import { Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, MenuItem, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TextField, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { adminApi } from '../adminApi'
import { tx } from '../i18n'
import type { CallRow } from './contracts'
import type { CallSelection, CallStatus, FixedScope, Scope } from './model'
import { PAGE_SIZE, validCorrelation } from './model'
import { bytes, duration, errorLabel, number, statusLabel, time } from './format'
import { Filters, filterWidth, ObservationNote, OutcomeDetails, Pagination, QueryState, registryLabel, hasLabel } from './Controls'

function CallDetails({ call, onClose, onExecution }: { call:CallRow; onClose:()=>void; onExecution?:(id:string)=>void }) {
  const [copied,setCopied]=useState(false)
  const [copyError,setCopyError]=useState(false)
  const fields: [string, string][] = [['Time',time(call.started_at)],['Recorded timestamp (UTC)',call.started_at],['MCP',call.source_id],['Tool',call.tool_id],['Profile',call.profile],['Duration',duration(call.duration_ms)],['Request size',bytes(call.request_bytes)],['Response size',bytes(call.response_bytes)],['Status',statusLabel(call.status)],['Error category',call.error_kind?errorLabel(call.error_kind):'—'],['Call ID',String(call.id)],['Correlation ID',call.correlation_id||'—']]
  return <Dialog open onClose={onClose} fullWidth maxWidth="sm" aria-labelledby="activity-call-title">
    <DialogTitle id="activity-call-title">{tx('Observed call')}</DialogTitle>
    <DialogContent dividers><Box component="dl" sx={{m:0,display:'grid',gridTemplateColumns:{xs:'1fr',sm:'minmax(120px, 1fr) 2fr'},gap:0.75}}>{fields.map(([label,value])=><Box key={label} sx={{display:'contents'}}><Typography component="dt" color="text.secondary" variant="body2">{tx(label)}</Typography><Typography component="dd" variant="body2" sx={{m:0,overflowWrap:'anywhere'}}>{value}</Typography></Box>)}</Box>
      {copyError&&<Alert severity="info">{tx('Copy is unavailable. Select the full correlation ID above.')}</Alert>}
      {call.correlation_id&&<Button size="small" onClick={async()=>{try{await navigator.clipboard.writeText(call.correlation_id!);setCopied(true)}catch{setCopyError(true)}}}>{tx(copied?'Copied':'Copy correlation ID')}</Button>}
    </DialogContent>
    <DialogActions>{onExecution&&call.correlation_id&&<Button onClick={()=>onExecution(call.correlation_id!)}>{tx('Open correlated execution')}</Button>}<Button onClick={onClose}>{tx('Close')}</Button></DialogActions>
  </Dialog>
}

export function Calls({ scope, selection, fixed = {}, chronological = false, onScope, onSelection, onReset, onExecution }: {
  scope:Scope; selection:CallSelection; fixed?:FixedScope; chronological?:boolean; onScope:(patch:Partial<Scope>)=>void;
  onSelection:(next:CallSelection)=>void; onReset:()=>void; onExecution?:(id:string)=>void
}) {
  const [detail,setDetail]=useState<CallRow|null>(null)
  const effective={...scope,...(fixed.source_id?{source_id:fixed.source_id}:{}),...(fixed.tool_id?{tool_id:fixed.tool_id}:{}),...selection,correlation_id:fixed.task_id||selection.correlation_id,direction:chronological?'asc' as const:'desc' as const,limit:PAGE_SIZE}
  const valid=validCorrelation(effective.correlation_id)
  const query=useQuery({queryKey:['activity-calls',effective],queryFn:()=>adminApi.activityCalls(effective),enabled:valid})
  const data=query.data
  const change=(patch:Partial<CallSelection>)=>onSelection({...selection,...patch,offset:0})
  return <Stack spacing={1.5} sx={{minWidth:0}}>
    <Filters scope={scope} fixed={fixed} data={data} onChange={onScope} onReset={onReset}>
      {!chronological&&<TextField select size="small" sx={filterWidth} label={tx('Status')} value={selection.status} onChange={e=>change({status:e.target.value as CallStatus})}>
        <MenuItem value="">{tx('All statuses')}</MenuItem>{['success','error','cancelled'].map(value=><MenuItem key={value} value={value}>{statusLabel(value)}</MenuItem>)}
      </TextField>}
    </Filters>
    <Stack direction="row" flexWrap="wrap" gap={1} alignItems="center" useFlexGap>
      <TextField size="small" label={tx('Correlation ID')} value={effective.correlation_id} disabled={Boolean(fixed.task_id)} error={!valid} helperText={!valid?tx('Enter a lowercase 32-character hexadecimal ID.'):undefined} onChange={e=>change({correlation_id:e.target.value.trim()})} sx={{...filterWidth,width:{xs:'100%',sm:320}}}/>
      <Button size="small" disabled={!valid||query.isFetching} onClick={()=>void query.refetch()}>{tx('Refresh')}</Button>
    </Stack>
    {valid&&<QueryState loading={query.isPending} error={query.error} retry={()=>void query.refetch()}/>}
    {valid&&data&&!query.isError&&<>
      <Typography variant="body2"><strong>{number(data.total)}</strong> {tx('Matching observed calls')}{chronological?' · '+tx('Ordered by call start, not execution sequence'):''}</Typography>
      <OutcomeDetails metrics={data.summary} breakdown={data.error_breakdown} onErrors={chronological?undefined:()=>change({status:'error'})} onCancelled={chronological?undefined:()=>change({status:'cancelled'})}/>
      {chronological&&data.correlation_sources&&<Box component="details"><Box component="summary" sx={{cursor:'pointer',typography:'body2'}}>{tx('Observed MCPs')}</Box><Typography variant="body2" sx={{overflowWrap:'anywhere',pl:2}}>{data.correlation_sources.map(id=>registryLabel(id,data.source_labels)).join(', ')||'—'}{data.correlation_sources_truncated?' …':''}</Typography></Box>}
      <TableContainer sx={{maxWidth:'100%',overflowX:'auto',maxHeight:{xs:'none',sm:'60vh'}}}><Table size="small" stickyHeader sx={{minWidth:710}}>
        <TableHead><TableRow><TableCell>{tx('Time')}</TableCell><TableCell>{tx('MCP / Tool')}</TableCell><TableCell>{tx('Profile')}</TableCell><TableCell align="right">{tx('Duration')}</TableCell><TableCell align="right">{tx('Response size')}</TableCell><TableCell>{tx('Status')}</TableCell></TableRow></TableHead>
        <TableBody>{data.rows.map(call=><TableRow key={call.id} hover>
          <TableCell sx={{whiteSpace:'nowrap'}}>{time(call.started_at)}</TableCell>
          <TableCell sx={{minWidth:200,maxWidth:300,overflowWrap:'anywhere'}}><Typography variant="caption" display="block" color="text.secondary">{registryLabel(call.source_id,data.source_labels)}{!hasLabel(call.source_id,data.source_labels)?' · '+tx('Historical / unregistered MCP'):''}</Typography><Button size="small" sx={{p:0,minWidth:0,textTransform:'none',textAlign:'left',justifyContent:'flex-start',overflowWrap:'anywhere'}} onClick={()=>setDetail(call)}>{call.tool_id}</Button>{registryLabel(call.tool_id,data.tool_labels)!==call.tool_id&&<Typography variant="caption" display="block">{registryLabel(call.tool_id,data.tool_labels)}</Typography>}</TableCell>
          <TableCell sx={{minWidth:110,overflowWrap:'anywhere'}}>{registryLabel(call.profile,data.profile_labels)}{registryLabel(call.profile,data.profile_labels)!==call.profile&&<Typography variant="caption" display="block">{call.profile}</Typography>}</TableCell>
          <TableCell align="right" sx={{whiteSpace:'nowrap'}}>{duration(call.duration_ms)}</TableCell><TableCell align="right" sx={{whiteSpace:'nowrap'}}>{bytes(call.response_bytes)}</TableCell>
          <TableCell><Typography variant="body2" color={call.status==='success'?'success.main':call.status==='cancelled'?'warning.main':call.status==='error'?'error.main':'text.secondary'}>{statusLabel(call.status)}</Typography>{call.error_kind&&<Typography variant="caption" color="text.secondary">{errorLabel(call.error_kind)}</Typography>}</TableCell>
        </TableRow>)}</TableBody>
      </Table></TableContainer>
      {data.total===0&&<Typography color="text.secondary" variant="body2">{tx('No matching recorded calls in period.')}</Typography>}
      <Pagination data={data} onChange={offset=>onSelection({...selection,offset})}/>
    </>}
    <ObservationNote/>
    {detail&&<CallDetails key={detail.id} call={detail} onClose={()=>setDetail(null)} onExecution={onExecution ? id=>{setDetail(null);onExecution(id)} : undefined}/>}
  </Stack>
}
