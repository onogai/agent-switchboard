import { Box, Button, MenuItem, Paper, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow, TableSortLabel, TextField, Typography } from '@mui/material'
import { useQuery } from '@tanstack/react-query'
import { adminApi } from '../adminApi'
import { tx } from '../i18n'
import type { AnalyticsRow, TimeBucket } from './contracts'
import type { AnalyticsSelection, CallStatus, Scope } from './model'
import { nextSort, PAGE_SIZE } from './model'
import { bucketTime, duration, number, rate } from './format'
import { Filters, filterWidth, filterSelectProps, MetricVolume, ObservationNote, OutcomeDetails, Pagination, PeriodSummary, QueryState, registryLabel, hasLabel, activityTableFrameSx, activityTableSx, activityValueSx, activityNameSx, useActivitySources } from './Controls'
import { SourceIcon } from '../GatewaySourceIcon'

function TimeSeries({ buckets }: { buckets: TimeBucket[] }) {
  const max = Math.max(1, ...buckets.map(b => b.observed_calls))
  return <Paper variant="outlined" sx={{minWidth:0,p:1.5}}>
    <Typography variant="caption" color="text.secondary">{tx('Observed calls by start time')} · {tx('Errors')} / {tx('Cancelled')} · {tx('Edge buckets may be partial')}</Typography>
    <Box role="img" aria-label={tx('Activity over time; exact counts in table below')} sx={{height:76,display:'flex',gap:'2px',alignItems:'flex-end',pt:1}}>
      {buckets.map(b => <Box key={b.bucket} data-observed-calls={b.observed_calls} title={`${bucketTime(b.start)} – ${bucketTime(b.end)}: ${b.observed_calls} ${tx('Observed calls')}, ${b.error_calls} ${tx('Errors')}, ${b.cancelled_calls} ${tx('Cancelled')}${b.partial ? ' · '+tx('Partial') : ''}`} sx={{flex:1,minWidth:0,height:`${100*b.observed_calls/max}%`,minHeight:b.observed_calls ? '2px' : '1px',display:'flex',flexDirection:'column-reverse',bgcolor:'divider',opacity:b.partial ? .65 : 1}}>
        <Box sx={{flex:b.success_calls,bgcolor:'primary.main'}}/><Box sx={{flex:b.error_calls,bgcolor:'error.main'}}/><Box sx={{flex:b.cancelled_calls,bgcolor:'warning.main'}}/><Box sx={{flex:b.unknown_outcome_calls,bgcolor:'text.secondary'}}/>
      </Box>)}
    </Box>
    <Stack direction="row" justifyContent="space-between"><Typography variant="caption">{buckets.length ? bucketTime(buckets[0].start) : ''}</Typography><Typography variant="caption">{buckets.length ? bucketTime(buckets[buckets.length-1].end) : ''}</Typography></Stack>
    <Stack direction="row" gap={2} flexWrap="wrap"><Typography variant="caption" color="primary.main">{tx('Success')}</Typography><Typography variant="caption" color="error.main">{tx('Errors')}</Typography><Typography variant="caption" color="warning.main">{tx('Cancelled')}</Typography>{buckets.some(b=>b.unknown_outcome_calls>0)&&<Typography variant="caption" color="text.secondary">{tx('Unknown outcome')}</Typography>}</Stack>
    <Box component="details"><Box component="summary" sx={{cursor:'pointer',typography:'caption'}}>{tx('Time bucket counts')}</Box><TableContainer component={Paper} variant="outlined" sx={{...activityTableFrameSx,maxHeight:240,mt:0.75}}><Table size="small" sx={activityTableSx}><TableHead><TableRow><TableCell>{tx('Start')}</TableCell><TableCell>{tx('End')}</TableCell><TableCell>{tx('Observed calls')}</TableCell><TableCell>{tx('Errors')}</TableCell><TableCell>{tx('Cancelled')}</TableCell></TableRow></TableHead><TableBody>{buckets.map(b => <TableRow key={b.bucket}><TableCell>{bucketTime(b.start)} {b.partial ? `(${tx('Partial')})` : ''}</TableCell><TableCell>{bucketTime(b.end)}</TableCell><TableCell>{b.observed_calls}</TableCell><TableCell>{b.error_calls}</TableCell><TableCell>{b.cancelled_calls}</TableCell></TableRow>)}</TableBody></Table></TableContainer></Box>
  </Paper>
}

const columns = [['group_id','MCP / Tool'],['observed_calls','Calls'],['error_rate','Error rate'],['avg_duration_ms','Avg latency'],['p95_duration_ms','P95 latency'],['avg_response_bytes','Avg response size'],['total_response_bytes','Total response size']]
export function Analytics({ scope, selection, onScope, onReset, onSelection, onCalls }: {
  scope:Scope; selection:AnalyticsSelection; onScope:(patch:Partial<Scope>)=>void; onReset:()=>void;
  onSelection:(next:AnalyticsSelection)=>void; onCalls:(row?:AnalyticsRow,status?:CallStatus)=>void
}) {
  const params={...scope,...selection,limit:PAGE_SIZE}
  const query=useQuery({queryKey:['activity-analytics',params],queryFn:()=>adminApi.activityAnalytics(params)})
  const data=query.data
  const sources=useActivitySources()
  return <Stack spacing={1.5} sx={{minWidth:0}}>
    <Filters scope={scope} data={data} onChange={onScope} onReset={onReset} onRefresh={()=>void query.refetch()} refreshDisabled={query.isFetching}
      extra={<TextField select size="small" {...filterSelectProps} label={tx('Group by')} value={selection.grouping} sx={filterWidth} onChange={e=>onSelection({...selection,grouping:e.target.value as AnalyticsSelection['grouping'],offset:0})}><MenuItem value="mcp">{tx('By MCP')}</MenuItem><MenuItem value="tool">{tx('By Tool')}</MenuItem></TextField>}/>
    <QueryState loading={query.isPending} error={query.error} retry={()=>void query.refetch()}/>
    {data && !query.isError && <>
      <PeriodSummary metrics={data.summary}/>
      <OutcomeDetails metrics={data.summary} breakdown={data.error_breakdown} onErrors={()=>onCalls(undefined,'error')} onCancelled={()=>onCalls(undefined,'cancelled')}/>
      {data.summary.observed_calls === 0 && <Typography color="text.secondary" variant="body2">{tx('No matching recorded calls in period.')}</Typography>}
      <TableContainer component={Paper} variant="outlined" sx={activityTableFrameSx}><Table size="small" sx={{...activityTableSx,minWidth:850}}>
        <TableHead><TableRow>{columns.map(([key,label],i)=><TableCell key={key} align={i?'right':'left'} sortDirection={selection.sort===key?selection.direction:false}><TableSortLabel active={selection.sort===key} direction={selection.sort===key?selection.direction:'desc'} onClick={()=>onSelection(nextSort(selection,key))}>{tx(label)}</TableSortLabel></TableCell>)}</TableRow></TableHead>
        <TableBody>{data.rows.map(row=><TableRow key={row.group_id} hover>
          <TableCell sx={{minWidth:180,maxWidth:260,overflowWrap:'anywhere'}}><Stack direction="row" alignItems="center" gap={1} sx={{minWidth:0}}><SourceIcon source={sources?.get(row.source_id)}/><Box sx={{minWidth:0}}><Button size="small" sx={activityNameSx} onClick={()=>onCalls(row)}>{selection.grouping==='mcp'?registryLabel(row.source_id,data.source_labels):registryLabel(row.group_id,data.tool_labels)}</Button>{selection.grouping==='mcp'&&registryLabel(row.source_id,data.source_labels)!==row.source_id&&<Typography variant="caption" display="block" color="text.secondary">{row.source_id}</Typography>}{selection.grouping==='tool'&&registryLabel(row.group_id,data.tool_labels)!==row.group_id&&<Typography variant="caption" display="block" color="text.secondary">{row.group_id}</Typography>}{selection.grouping==='tool'&&!hasLabel(row.group_id,data.tool_labels)&&<Typography variant="caption" display="block" color="text.secondary">{tx('Historical / unavailable tool')}</Typography>}{!hasLabel(row.source_id,data.source_labels)&&<Typography variant="caption" display="block" color="text.secondary">{tx('Historical / unregistered MCP')}</Typography>}{row.observed_calls===0&&<Typography variant="caption" display="block" color="text.secondary">{tx('No calls in period (matching filters)')}</Typography>}</Box></Stack></TableCell>
          <TableCell align="right"><Button size="small" sx={activityValueSx} onClick={()=>onCalls(row)}>{number(row.observed_calls)}</Button></TableCell>
          <TableCell align="right"><Button size="small" sx={{...activityValueSx,color:row.error_calls?'error.main':'text.primary'}} disabled={!row.observed_calls} onClick={()=>onCalls(row,'error')}>{rate(row.error_rate)}</Button><Typography variant="caption" display="block" color="text.secondary">{number(row.error_calls)}/{number(row.observed_calls)}</Typography>{row.cancelled_calls>0&&<Button size="small" sx={{...activityValueSx,color:'warning.main'}} onClick={()=>onCalls(row,'cancelled')}>{number(row.cancelled_calls)} {tx('Cancelled')}</Button>}</TableCell>
          <TableCell align="right"><Button size="small" sx={activityValueSx} onClick={()=>onCalls(row)}>{duration(row.avg_duration_ms)}</Button></TableCell>
          <TableCell align="right"><Button size="small" sx={activityValueSx} onClick={()=>onCalls(row)}>{duration(row.p95_duration_ms)}</Button></TableCell>
          <TableCell align="right"><Button size="small" sx={activityValueSx} onClick={()=>onCalls(row)}><Box component="span"><MetricVolume metrics={row} average/></Box></Button></TableCell>
          <TableCell align="right"><Button size="small" sx={activityValueSx} onClick={()=>onCalls(row)}><Box component="span"><MetricVolume metrics={row}/></Box></Button></TableCell>
        </TableRow>)}</TableBody>
      </Table></TableContainer>
      <Pagination data={data} onChange={offset=>onSelection({...selection,offset})}/>
      <Typography variant="caption" color="text.secondary">{tx('Error rate = errors / all observed calls; cancellations are separate. Latency uses all statuses; P95 is exact nearest rank. Response measurements use known sizes only. Metric links open matching calls, not latency or size thresholds.')}</Typography>
      <TimeSeries buckets={data.series}/>
    </>}
    <ObservationNote/>
  </Stack>
}
