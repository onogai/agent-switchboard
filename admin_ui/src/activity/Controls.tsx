import { Alert, Box, Button, CircularProgress, MenuItem, Stack, TextField, Typography } from '@mui/material'
import { RefreshRounded } from '@mui/icons-material'
import { useQuery } from '@tanstack/react-query'
import { adminApi, type GatewaySource } from '../adminApi'
import type { ReactNode } from 'react'
import { tx } from '../i18n'
import type { ActivityPageResult, ObservedMetrics } from './contracts'
import type { FixedScope, Scope } from './model'
import { previousOffset } from './model'
import { bytes, errorLabel, number, rate, responseCoverage } from './format'

// Match Gateway's outlined surfaces, muted headers, and dense desktop rows.
export const activityTableFrameSx = { width: '100%', maxWidth: '100%', minWidth: 0, overflowX: 'auto', bgcolor: 'background.paper' } as const
export const activityTableSx = {
  '& .MuiTableCell-root': { px: 1.5, py: 0.6, borderColor: 'divider', verticalAlign: 'middle' },
  '& .MuiTableCell-head': { bgcolor: 'action.hover', color: 'text.secondary', fontSize: 12, fontWeight: 600 },
  '& .MuiTableBody-root .MuiTableRow-root': { height: { sm: 46 } },
  '& .MuiTableCell-alignRight': { fontVariantNumeric: 'tabular-nums' },
  '& .MuiTableBody-root .MuiTableRow-root:last-child .MuiTableCell-root': { borderBottom: 0 },
} as const
export const activityValueSx = {
  minWidth: 0, minHeight: { xs: 36, sm: 22 }, px: 0.5, py: 0,
  color: 'text.primary', fontSize: 13, lineHeight: 1.35, fontWeight: 600,
  fontVariantNumeric: 'tabular-nums', textTransform: 'none',
  '&:hover': { bgcolor: 'action.hover', textDecoration: 'underline' },
} as const
export const activityNameSx = {
  ...activityValueSx, px: 0, fontWeight: 700, fontVariantNumeric: 'normal',
  textAlign: 'left', justifyContent: 'flex-start', overflowWrap: 'anywhere',
} as const
export const filterWidth = {
  flex: { xs: '1 1 calc(50% - 8px)', sm: '0 1 152px' }, width: { xs: 'calc(50% - 8px)', sm: 152 }, minWidth: 0, maxWidth: '100%',
  '& .MuiInputBase-root': { minHeight: { xs: 40, md: 36 }, minWidth: 0 },
  '& .MuiSelect-select': { overflow: 'hidden', textOverflow: 'ellipsis', whiteSpace: 'nowrap' },
} as const
export const filterLayout = { minWidth: 0, rowGap: 1.5 }
export const filterSelectProps = { InputLabelProps: { shrink: true }, SelectProps: { displayEmpty: true } }
const toolbarButtonSx = { minHeight: { xs: 40, md: 36 }, whiteSpace: 'nowrap' } as const
const indexSources = (data: { sources: GatewaySource[] }) => new Map(data.sources.map(source => [source.id, source]))
// Reuse Gateway's catalog query/cache for icons only; missing metadata must not block Activity.
export function useActivitySources() {
  return useQuery({ queryKey: ['gateway-sources'], queryFn: adminApi.sources, select: indexSources, staleTime: 60_000 }).data
}
const options = (values: string[], selected: string) => Array.from(new Set([...values, ...(selected ? [selected] : [])])).sort()
export const hasLabel = (id: string, labels?: Record<string, string>) => Boolean(labels && Object.prototype.hasOwnProperty.call(labels,id))
export const registryLabel = (id: string, labels?: Record<string, string>) => hasLabel(id,labels) ? labels![id] || id : id

export function Filters({ scope, fixed = {}, data, onChange, onReset, onRefresh, refreshDisabled, children, extra }: {
  scope: Scope; fixed?: FixedScope; data?: ActivityPageResult<unknown>; onChange: (patch: Partial<Scope>) => void;
  onReset: () => void; onRefresh: () => void; refreshDisabled?: boolean; children?: ReactNode; extra?: ReactNode
}) {
  const sources = options([...(data?.filters.source_id || []), ...Object.keys(data?.source_labels || {})], scope.source_id)
  const tools = options(data?.filters.tool_id || [], scope.tool_id)
  const profiles = options([...(data?.filters.profile || []), ...Object.keys(data?.profile_labels || {})], scope.profile)
  return <>
    <Stack direction="row" flexWrap="wrap" gap={1} alignItems="center" useFlexGap sx={filterLayout}>
      <TextField select size="small" {...filterSelectProps} sx={filterWidth} label={tx('Period')} value={scope.hours} onChange={e => onChange({hours: Number(e.target.value)})}>
        {[[1, 'Last hour'], [24, 'Last 24 hours'], [168, 'Last 7 days'], [720, 'Last 30 days']].map(([value,label]) => <MenuItem key={value} value={value}>{tx(String(label))}</MenuItem>)}
      </TextField>
      <TextField select size="small" {...filterSelectProps} sx={filterWidth} label="MCP" value={scope.source_id} disabled={Boolean(fixed.source_id || fixed.tool_id)} onChange={e => onChange({source_id: e.target.value})}>
        <MenuItem value="">{tx('All MCPs')}</MenuItem>{sources.map(id => <MenuItem key={id} value={id}>{registryLabel(id,data?.source_labels)!==id ? `${registryLabel(id,data?.source_labels)} · ${id}` : id}</MenuItem>)}
      </TextField>
      {children}
      <TextField select size="small" {...filterSelectProps} sx={filterWidth} label={tx('Tool')} value={scope.tool_id} disabled={Boolean(fixed.tool_id)} onChange={e => onChange({tool_id: e.target.value})}>
        <MenuItem value="">{tx('All tools')}</MenuItem>{tools.filter(id => id === scope.tool_id || !scope.source_id || id.startsWith(scope.source_id + '/')).map(id => <MenuItem key={id} value={id} sx={{overflowWrap:'anywhere',whiteSpace:'normal'}}>{id}</MenuItem>)}
      </TextField>
      <TextField select size="small" {...filterSelectProps} sx={filterWidth} label={tx('Profile')} value={scope.profile} onChange={e => onChange({profile:e.target.value})}>
        <MenuItem value="">{tx('All profiles')}</MenuItem>{profiles.map(id => <MenuItem key={id} value={id}>{registryLabel(id,data?.profile_labels)!==id ? `${registryLabel(id,data?.profile_labels)} · ${id}` : id}</MenuItem>)}
      </TextField>
      {extra}
      <Stack direction="row" gap={1} flexWrap="wrap" useFlexGap>
        <Button size="small" variant="outlined" sx={toolbarButtonSx} onClick={onReset}>{tx('Reset filters')}</Button>
        <Button size="small" variant="outlined" sx={toolbarButtonSx} startIcon={<RefreshRounded />} disabled={refreshDisabled} onClick={onRefresh}>{tx('Refresh')}</Button>
      </Stack>
    </Stack>
    {!!data?.truncated_filters.length && <Typography variant="caption" color="text.secondary">{tx('Filter options are limited; narrow the MCP or period.')}</Typography>}
  </>
}

export function QueryState({ loading, error, retry }: { loading: boolean; error: Error | null; retry: () => void }) {
  if (error) return <Alert severity="error" action={<Button onClick={retry} color="inherit">{tx('Retry')}</Button>}>{tx('Activity observations are unavailable')}</Alert>
  return loading ? <Box sx={{py:2}}><CircularProgress size={24} aria-label={tx('Loading activity')} /></Box> : null
}

export function Pagination({ data, onChange }: { data: ActivityPageResult<unknown>; onChange: (offset:number) => void }) {
  return <>
    <Stack direction="row" justifyContent="space-between" alignItems="center" gap={1}>
      <Button size="small" disabled={!data.offset} onClick={() => onChange(previousOffset(data.offset))}>{tx('Previous')}</Button>
      <Stack spacing={0.25} alignItems="center">
        <Typography variant="caption" textAlign="center">{data.rows.length ? `${number(data.offset+1)}–${number(data.offset+data.rows.length)} / ${number(data.total)}` : data.total > 0 ? tx('No rows on this page · {total} total',{total:number(data.total)}) : `0 / ${number(data.total)}`}</Typography>
        {!data.rows.length&&data.offset>0&&<Button size="small" onClick={()=>onChange(0)}>{tx('First page')}</Button>}
      </Stack>
      <Button size="small" disabled={data.next_offset === null} onClick={() => data.next_offset !== null && onChange(data.next_offset)}>{tx('Next')}</Button>
    </Stack>
    {data.offset_capped && <Typography variant="caption" color="text.secondary">{tx('Page limit reached. Narrow the period or filters.')}</Typography>}
  </>
}

export function MetricVolume({ metrics, average = false }: { metrics: ObservedMetrics; average?: boolean }) {
  return <>{bytes(average ? metrics.avg_response_bytes : metrics.total_response_bytes)}{responseCoverage(metrics) && <Typography variant="caption" display="block" color="text.secondary">{responseCoverage(metrics)}</Typography>}</>
}
export function OutcomeDetails({ metrics, breakdown, onErrors, onCancelled }: { metrics: ObservedMetrics; breakdown: Record<string,number>; onErrors?: () => void; onCancelled?: () => void }) {
  return <Box component="details" sx={{minWidth:0}}>
    <Box component="summary" sx={{cursor:'pointer',typography:'body2'}}>{tx('Outcomes')} · {number(metrics.success_calls)} {tx('Success')} · {number(metrics.error_calls)} {tx('Errors')} · {number(metrics.cancelled_calls)} {tx('Cancelled')}{metrics.unknown_outcome_calls>0?` · ${number(metrics.unknown_outcome_calls)} ${tx('Unknown outcome')}`:''}</Box>
    <Stack spacing={0.5} alignItems="flex-start" sx={{pl:2,pt:1}}>
      {Object.entries(breakdown).sort(([a],[b]) => a.localeCompare(b)).map(([kind,count]) => <Typography variant="body2" key={kind}>{errorLabel(kind)}: {number(count)}</Typography>)}
      {onErrors && metrics.error_calls > 0 && <Button size="small" onClick={onErrors}>{tx('View error calls')}</Button>}
      {onCancelled && metrics.cancelled_calls > 0 && <Button size="small" onClick={onCancelled}>{tx('View cancelled calls')}</Button>}
    </Stack>
  </Box>
}
export function PeriodSummary({ metrics }: { metrics: ObservedMetrics }) {
  return <Stack direction="row" gap={2} flexWrap="wrap" useFlexGap alignItems="baseline">
    <Typography variant="body2"><strong>{number(metrics.observed_calls)}</strong> {tx('Observed calls')}</Typography>
    <Typography variant="body2"><Box component="strong" sx={{color:metrics.error_calls?'error.main':'text.primary'}}>{number(metrics.error_calls)} · {rate(metrics.error_rate)}</Box> {tx('Errors')}</Typography>
    <Typography variant="body2"><strong>{bytes(metrics.total_response_bytes)}</strong> {tx('Response volume')}{responseCoverage(metrics) && <Typography component="span" variant="caption" color="text.secondary"> · {responseCoverage(metrics)}</Typography>}</Typography>
  </Stack>
}
export function ObservationNote() {
  return <Typography variant="caption" color="text.secondary">{tx('Best-effort observations of calls reaching the Registry, not upstream invocations. 30-day retention; local timestamps. Response bytes are approximate, not tokens. — means no measurement.')}</Typography>
}
