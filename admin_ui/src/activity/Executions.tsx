import { useState } from 'react'
import { Alert, Button, Paper, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TableSortLabel, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { adminApi } from '../adminApi'
import { tx } from '../i18n'
import type { ExecutionsSelection, Scope } from './model'
import { PAGE_SIZE, nextSort } from './model'
import { number, rate, time } from './format'
import { Calls } from './Calls'
import { Filters, MetricVolume, ObservationNote, Pagination, QueryState, activityTableFrameSx, activityTableSx, activityNameSx } from './Controls'

export function Executions({ scope, selection, onScope, onReset, onSelection, onOpen, onCalls, onBack }: {
  scope:Scope; selection:ExecutionsSelection; onScope:(patch:Partial<Scope>)=>void; onReset:()=>void;
  onSelection:(next:ExecutionsSelection)=>void; onOpen:(id:string)=>void; onCalls:(id:string)=>void; onBack:()=>void
}) {
  if(selection.correlation_id) return <ExecutionDetail key={selection.correlation_id} scope={scope} selection={selection} onScope={onScope} onReset={onReset} onSelection={onSelection} onCalls={onCalls} onBack={onBack}/>
  return <ExecutionList scope={scope} selection={selection} onScope={onScope} onReset={onReset} onSelection={onSelection} onOpen={onOpen}/>
}

function ExecutionDetail({ scope, selection, onScope, onReset, onSelection, onCalls, onBack }: {
  scope:Scope; selection:ExecutionsSelection; onScope:(patch:Partial<Scope>)=>void; onReset:()=>void;
  onSelection:(next:ExecutionsSelection)=>void; onCalls:(id:string)=>void; onBack:()=>void
}) {
  const id=selection.correlation_id
  const [copyState,setCopyState]=useState('')
  return <Stack spacing={1.5} sx={{minWidth:0}}>
    <Stack direction="row" flexWrap="wrap" gap={1} alignItems="center"><Button size="small" onClick={onBack}>{tx('Back')}</Button><Button size="small" onClick={()=>onCalls(id)}>{tx('Open in Calls')}</Button><Button size="small" onClick={()=>onScope({source_id:'',tool_id:'',profile:''})}>{tx('Show all calls for this ID in period')}</Button></Stack>
    <Typography variant="subtitle2">{tx('Correlation ID')}</Typography><Typography variant="body2" sx={{overflowWrap:'anywhere'}}>{id}</Typography>
    <Button size="small" sx={{alignSelf:'flex-start'}} onClick={async()=>{try{await navigator.clipboard.writeText(id);setCopyState('Copied')}catch{setCopyState('Copy unavailable; select the ID above.')}}}>{tx('Copy correlation ID')}</Button>{copyState&&<Typography variant="caption">{tx(copyState)}</Typography>}
    <Alert severity="info">{tx('Observed group within the selected period and filters. A correlation ID is optional, reusable metadata, not a Tasks Job or complete trace. Calls may overlap.')}</Alert>
    <Calls scope={scope} fixed={{task_id:id}} chronological selection={{status:'',correlation_id:id,offset:selection.detailOffset}} onScope={onScope} onReset={onReset} onSelection={next=>onSelection({...selection,detailOffset:next.offset})}/>
  </Stack>
}

const columns=[['last_started_at','Last observed start'],['observed_calls','Calls'],['error_calls','Errors'],['total_response_bytes','Total response size']]
function ExecutionList({ scope,selection,onScope,onReset,onSelection,onOpen }: {
  scope:Scope;selection:ExecutionsSelection;onScope:(patch:Partial<Scope>)=>void;onReset:()=>void;onSelection:(next:ExecutionsSelection)=>void;onOpen:(id:string)=>void
}) {
  const params={...scope,sort:selection.sort,direction:selection.direction,offset:selection.offset,limit:PAGE_SIZE}
  const query=useQuery({queryKey:['activity-executions',params],queryFn:()=>adminApi.activityExecutions(params)})
  const data=query.data
  const sortable=(key:string,label:string)=> <TableSortLabel active={selection.sort===key} direction={selection.sort===key?selection.direction:'desc'} onClick={()=>onSelection(nextSort(selection,key))}>{tx(label)}</TableSortLabel>
  return <Stack spacing={1.5} sx={{minWidth:0}}>
    <Filters scope={scope} data={data} onChange={onScope} onReset={onReset} onRefresh={()=>void query.refetch()} refreshDisabled={query.isFetching}/>
    <Typography variant="body2" color="text.secondary">{tx('Executions are observed groups of calls with the same correlation ID; not Job records or complete traces. Group metrics reflect only matching calls.')}</Typography>
    <QueryState loading={query.isPending} error={query.error} retry={()=>void query.refetch()}/>
    {data&&!query.isError&&<>
      <Typography variant="body2">{tx('Correlation coverage')}: <strong>{number(data.coverage.tagged_observed_calls)} / {number(data.coverage.observed_calls)} ({rate(data.coverage.observed_calls?data.coverage.tagged_observed_calls/data.coverage.observed_calls:null)})</strong></Typography>
      <TableContainer component={Paper} variant="outlined" sx={activityTableFrameSx}><Table size="small" sx={{...activityTableSx,minWidth:850}}><TableHead><TableRow><TableCell>{tx('Correlation ID')}</TableCell><TableCell>{tx('First observed start')}</TableCell><TableCell sortDirection={selection.sort===columns[0][0]?selection.direction:false}>{sortable(...columns[0] as [string,string])}</TableCell><TableCell align="right" sortDirection={selection.sort===columns[1][0]?selection.direction:false}>{sortable(...columns[1] as [string,string])}</TableCell><TableCell align="right">{tx('MCPs')}</TableCell><TableCell align="right" sortDirection={selection.sort===columns[2][0]?selection.direction:false}>{sortable(...columns[2] as [string,string])}</TableCell><TableCell align="right">{tx('Cancelled')}</TableCell><TableCell align="right" sortDirection={selection.sort===columns[3][0]?selection.direction:false}>{sortable(...columns[3] as [string,string])}</TableCell></TableRow></TableHead>
        <TableBody>{data.rows.map(row=><TableRow key={row.correlation_id} hover><TableCell><Button size="small" sx={activityNameSx} title={row.correlation_id} onClick={()=>onOpen(row.correlation_id)}>{row.correlation_id.slice(0,8)}…</Button></TableCell><TableCell sx={{whiteSpace:'nowrap'}}>{time(row.first_started_at)}</TableCell><TableCell sx={{whiteSpace:'nowrap'}}>{time(row.last_started_at)}</TableCell><TableCell align="right">{number(row.observed_calls)}</TableCell><TableCell align="right">{number(row.distinct_mcps)}</TableCell><TableCell align="right" sx={{color:row.error_calls?'error.main':'text.primary'}}>{number(row.error_calls)}</TableCell><TableCell align="right">{number(row.cancelled_calls)}</TableCell><TableCell align="right"><MetricVolume metrics={row}/></TableCell></TableRow>)}</TableBody>
      </Table></TableContainer>
      {data.total===0&&<Typography color="text.secondary">{tx('No correlated groups in the matching observations. Untagged calls remain in Calls.')}</Typography>}
      <Pagination data={data} onChange={offset=>onSelection({...selection,offset})}/>
    </>}
    <ObservationNote/>
  </Stack>
}
