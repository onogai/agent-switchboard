import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  Alert, Box, Button, CircularProgress, Dialog, DialogActions, DialogContent, DialogTitle,
  MenuItem, Stack, Table, TableBody, TableCell, TableContainer, TableHead, TableRow,
  TextField, Typography,
} from '@mui/material'
import { tx, languageTag } from './i18n'
import { adminApi, type ActivityFilters } from './adminApi'

export type ActivityScope = { source_id?: string; tool_id?: string; task_id?: string }
const sizes = (n: number | null) => n === null ? '—' : n < 1024 ? n + ' B' :
  (n / 1024).toLocaleString(languageTag(), { maximumFractionDigits: 1 }) + ' KiB'
const duration = (ms: number | null) => ms === null ? '—' :
  ms < 1000 ? Math.round(ms) + ' ms' : (ms / 1000).toLocaleString(languageTag(), { maximumFractionDigits: 2 }) + ' s'

const errorLabels: Record<string, string> = {
  denied: 'Access denied', validation: 'Validation error', timeout: 'Timeout',
  upstream_error: 'Upstream error', transport_error: 'Transport error',
  internal_error: 'Internal error',
}

export function ActivityPanel({ scope = {} }: { scope?: ActivityScope }) {
  const [hours, setHours] = useState(scope.task_id ? 720 : 24)
  const [source, setSource] = useState(scope.source_id || '')
  const [tool, setTool] = useState(scope.tool_id || '')
  const [profile, setProfile] = useState('')
  const [status, setStatus] = useState('')
  const [offset, setOffset] = useState(0)
  const [taskId, setTaskId] = useState(scope.task_id || '')
  const validTaskId = !taskId || /^[a-f0-9]{32}$/.test(taskId)
  const filters: ActivityFilters = { hours, source_id: source, tool_id: tool, profile, status, offset, task_id: taskId }
  const query = useQuery({ queryKey: ['gateway-activity', filters], queryFn: () => adminApi.activity(filters), enabled: validTaskId })
  const data = query.data
  const options = (values: string[] = [], selected: string) => Array.from(new Set([...values, ...(selected ? [selected] : [])])).sort()
  const update = (set: (v: string) => void) => (v: string) => { set(v); setOffset(0) }
  return <Stack spacing={2} sx={{ minWidth: 0 }}>
    <Stack direction="row" gap={1} flexWrap="wrap" useFlexGap alignItems="center"
      sx={{ '& .MuiFormControl-root': { width: { xs: '100%', sm: 'auto' }, minWidth: { xs: 0, sm: undefined }, maxWidth: { xs: '100%' } } }}>
      <TextField select size="small" label="Period" value={hours} onChange={e => { setHours(Number(e.target.value)); setOffset(0) }}>
        <MenuItem value={1}>Last hour</MenuItem>
        <MenuItem value={24}>Last 24 hours</MenuItem>
        <MenuItem value={168}>Last 7 days</MenuItem>
        <MenuItem value={720}>Last 30 days</MenuItem>
      </TextField>
      <TextField select size="small" label="MCP" value={source} disabled={Boolean(scope.source_id || scope.tool_id)}
        sx={{ minWidth: 130 }} onChange={e => { setSource(e.target.value); setTool(''); setOffset(0) }}>
        <MenuItem value="">All MCPs</MenuItem>
        {options(data?.filters.source_id, source).map(v => <MenuItem key={v} value={v}>{v}</MenuItem>)}
      </TextField>
      <TextField select size="small" label="Tool" value={tool} disabled={Boolean(scope.tool_id)}
        sx={{ minWidth: { xs: 0, sm: 140 }, maxWidth: { xs: '100%', sm: 320 } }} onChange={e => update(setTool)(e.target.value)}>
        <MenuItem value="">All tools</MenuItem>
        {options(data?.filters.tool_id, tool).filter(v => !source || v.startsWith(source + '/'))
          .map(v => <MenuItem key={v} value={v}>{v}</MenuItem>)}
      </TextField>
      <TextField select size="small" label="Profile" value={profile} sx={{ minWidth: 130 }}
        onChange={e => update(setProfile)(e.target.value)}>
        <MenuItem value="">All profiles</MenuItem>
        {options(data?.filters.profile, profile).map(v => <MenuItem key={v} value={v}>{v}</MenuItem>)}
      </TextField>
      <TextField select size="small" label="Status" value={status} sx={{ minWidth: 120 }}
        onChange={e => update(setStatus)(e.target.value)}>
        <MenuItem value="">All statuses</MenuItem>
        <MenuItem value="success">Success</MenuItem>
        <MenuItem value="error">Error</MenuItem>
        <MenuItem value="cancelled">Cancelled</MenuItem>
      </TextField>
      <TextField size="small" label="Task ID" value={taskId} disabled={Boolean(scope.task_id)}
        error={!validTaskId} onChange={e => update(setTaskId)(e.target.value.trim())}
        inputProps={{ maxLength: 32 }} sx={{ minWidth: 150 }} />
      <Button size="small" disabled={query.isFetching || !validTaskId} onClick={() => { void query.refetch() }}>Refresh</Button>
    </Stack>
    {!validTaskId ? <Alert severity="info">Enter a 32-character task ID.</Alert> : query.isError ? <Alert severity="error">{query.error.message}</Alert> :
      !data ? <CircularProgress size={24} /> : <>
      <Stack direction="row" gap={3} flexWrap="wrap">
        {[[tx('Calls'), data.summary.calls.toLocaleString(languageTag())],
          [tx('Errors / cancelled'), data.summary.errors.toLocaleString(languageTag())],
          [tx('Average duration'), duration(data.summary.avg_duration_ms)],
          [tx('Total request size'), sizes(data.summary.request_bytes)],
          [tx('Total response size'), sizes(data.summary.response_bytes)]].map(([label, value]) =>
          <Box key={label}><Typography variant="caption" color="text.secondary">{label}</Typography>
            <Typography variant="h6" fontWeight={700}>{value}</Typography></Box>)}
      </Stack>
      <TableContainer sx={{ maxWidth: '100%', overflowX: 'auto', maxHeight: { xs: 'none', sm: '55vh' } }}>
        <Table size="small" stickyHeader sx={{ minWidth: { xs: 740, sm: 0 } }}>
          <TableHead><TableRow>
            <TableCell>Time</TableCell><TableCell>Tool</TableCell><TableCell>Profile</TableCell>
            <TableCell>Duration</TableCell><TableCell>Request size</TableCell><TableCell>Response size</TableCell><TableCell>Status</TableCell>
          </TableRow></TableHead>
          <TableBody>{data.events.map(e => <TableRow key={e.id} hover>
            <TableCell sx={{ whiteSpace: 'nowrap' }}>{new Date(e.started_at).toLocaleString(languageTag())}</TableCell>
            <TableCell sx={{ overflowWrap: 'anywhere' }}>{e.tool_id}{e.task_id && !scope.task_id && <Typography variant="caption" display="block" color="text.secondary" sx={{ overflowWrap: 'anywhere' }}>{e.task_id}</Typography>}</TableCell><TableCell>{e.profile}</TableCell>
            <TableCell>{duration(e.duration_ms)}</TableCell><TableCell>{sizes(e.request_bytes)}</TableCell>
            <TableCell>{sizes(e.response_bytes)}</TableCell>
            <TableCell><Typography variant="body2" color={e.status === 'success' ? 'success.main' : 'error.main'}>
              {tx(e.status === 'success' ? 'Success' : e.status === 'cancelled' ? 'Cancelled' : 'Error')}
            </Typography>
              {e.error_kind && <Typography variant="caption" color="text.secondary">
                {tx(errorLabels[e.error_kind] || 'Error')}
              </Typography>}
            </TableCell>
          </TableRow>)}</TableBody>
        </Table>
      </TableContainer>
      {!data.events.length && <Typography color="text.secondary">No tool calls found.</Typography>}
      <Stack direction="row" justifyContent="space-between" alignItems="center">
        <Button disabled={offset === 0} onClick={() => setOffset(Math.max(0, offset - 200))}>Previous</Button>
        <Typography variant="caption">{data.events.length ? offset + 1 : 0}–{offset + data.events.length} / {data.summary.calls}</Typography>
        <Button disabled={offset + data.events.length >= data.summary.calls} onClick={() => setOffset(offset + 200)}>Next</Button>
      </Stack>
      </>}
    <Typography variant="caption" color="text.secondary">Tool calls reaching the Registry only. History is retained for 30 days. Sizes are approximate JSON bytes; content is not stored.</Typography>
  </Stack>
}

export function ActivityPage() {
  return <Stack spacing={2}><Typography variant="h5" fontWeight={750}>Activity</Typography><ActivityPanel /></Stack>
}

export function ActivityDialog({ scope, onClose }: { scope: ActivityScope; onClose: () => void }) {
  return <Dialog open onClose={onClose} fullWidth maxWidth="lg" sx={{ '& .MuiDialog-paper': { m: { xs: 1, sm: 4 }, width: { xs: 'calc(100% - 16px)', sm: 'calc(100% - 64px)' } } }}>
    <DialogTitle sx={{ overflowWrap: 'anywhere' }}>{tx('Activity')} · {scope.task_id || scope.tool_id || scope.source_id}</DialogTitle>
    <DialogContent dividers><ActivityPanel scope={scope} /></DialogContent>
    <DialogActions><Button onClick={onClose}>Close</Button></DialogActions>
  </Dialog>
}
