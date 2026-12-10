import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import {
  Alert, Box, Button, Card, CardContent, Chip, Dialog, DialogActions, DialogContent,
  DialogTitle, Stack, Typography,
} from '@mui/material'
import { adminApi, type HostInstallation, type HostLifecycleAction } from './adminApi'
import { hostActionLabel, hostProcessLabel, hostRequestLabel, hostRuntimeLabel } from './hostLabels'

export function HostInstalledPanel({ rows, onOperation }: {
  rows: HostInstallation[]; onOperation: (action: 'update' | 'uninstall', id: string) => void
}) {
  const client = useQueryClient()
  const [detail, setDetail] = useState<{ target: string; view: 'inspect' | 'logs' } | null>(null)
  const [confirmation, setConfirmation] = useState<{ action: HostLifecycleAction; target?: string } | null>(null)
  const runtime = useQuery({ queryKey: ['host-runtime'], queryFn: adminApi.hostRuntime, retry: false, refetchInterval: 5000 })
  const inspect = useQuery({ queryKey: ['host-detail', detail?.target, detail?.view], enabled: detail !== null,
    queryFn: async () => detail!.view === 'logs' ? adminApi.hostLogs(detail!.target) : adminApi.hostInspectInstallation(detail!.target), retry: false })
  const mutate = useMutation({
    mutationFn: ({ action, target }: { action: HostLifecycleAction; target?: string }) => adminApi.hostLifecycle(action, target),
    onSuccess: () => {
      setConfirmation(null)
      void client.invalidateQueries({ queryKey: ['host-runtime'] })
      void client.invalidateQueries({ queryKey: ['host-installed'] })
      void client.invalidateQueries({ queryKey: ['host-operations'] })
    },
  })
  const status = runtime.data
  const pending = (target: string | null) => status?.requests.some(r => r.target === target && (r.status === 'queued' || r.status === 'running'))
  const disablePending = status?.requests.some(r => r.action === 'disable' && (r.status === 'queued' || r.status === 'running'))
  const unavailable = !status || status.observed.phase === 'unavailable'
  const confirmedStopped = status?.physical?.observed === 'stopped' && status.physical.desired_running === false
  const busy = !!status?.observed.busy
  const request = (action: HostLifecycleAction, target?: string) => {
    mutate.reset()
    setConfirmation({ action, target })
  }
  return <Stack spacing={2}>
    <Card><CardContent>
      <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }}>
        <Typography variant="h6" sx={{ flex: 1 }}>Runtime</Typography>
        <Chip label={hostRuntimeLabel(status?.observed.phase || 'unavailable')} color={unavailable ? 'default' : status?.observed.phase === 'active' ? 'success' : 'default'} />
        {status && <Chip variant="outlined" label={status.activation_requested ? 'Activation requested' : 'Deactivation requested'} />}
        <Button onClick={() => request('enable')} disabled={(unavailable && !confirmedStopped) || pending(null) || mutate.isPending}>Enable runtime</Button>
        <Button color="error" onClick={() => request('disable')} disabled={!status || disablePending || mutate.isPending}>Disable runtime</Button>
      </Stack>
      {confirmedStopped
        ? <Alert severity="info" sx={{ mt: 1 }}>Container last confirmed stopped by local operator. Use ./switchboard host start.</Alert>
        : unavailable && <Alert severity="warning" sx={{ mt: 1 }}>Host unavailable. Check container status with the local host CLI. Unreachable does not mean stopped.</Alert>}
      {busy && <Typography color="text.secondary">Backend work in progress.</Typography>}
      {runtime.error && <Alert severity="error">{runtime.error.message}</Alert>}
      {status?.requests.slice(0, 3).map(r => <Typography key={r.id} variant="body2" sx={{ mt: 1, overflowWrap: 'anywhere' }}>
        {hostActionLabel(r.action)}{r.target ? ' · ' + r.target : ''} · {hostRequestLabel(r.status)}{r.outcome ? ' · ' + r.outcome : ''}
      </Typography>)}
    </CardContent></Card>
    <Card><CardContent>
      <Typography variant="h6">Installed MCPs and deferred candidates</Typography>
      {rows.filter(row => row.installation.installed || row.installation.deferred_operation).map(row => {
        const { installation, deployment } = row
        const process = status?.observed.processes.find(p => p.id === installation.id)
        return <Box key={installation.id} sx={{ py: 1.5, borderBottom: 1, borderColor: 'divider' }}>
          <Stack direction="row" spacing={1} useFlexGap flexWrap="wrap" alignItems="center">
            <Typography fontWeight={600}>{installation.id}</Typography>
            {installation.deferred_operation && <Chip size="small" label="Deferred candidate" />}
            <Chip size="small" label={installation.enabled ? 'Activation requested' : 'Deactivation requested'} />
            <Chip size="small" label={hostProcessLabel(process?.status || 'unknown')} />
            <Chip size="small" label={!deployment ? 'No deployment' : deployment.gate_closed ? 'Deployment gated' : 'Deployment gate open'} />
            {row.source_enabled !== null && <Chip size="small" variant="outlined" label={row.source_enabled ? 'Registry source enabled' : 'Registry source disabled'} />}
          </Stack>
          <Typography variant="body2" sx={{ mt: .5, overflowWrap: 'anywhere' }}>{row.commit || ''} · {row.endpoint || ''}</Typography>
          <Typography variant="caption" color="text.secondary">Registry observation: {row.source_status || 'unknown'} · Last catalog discovery: {row.last_discovery || '—'}</Typography>
          <Stack direction="row" spacing={.5} useFlexGap flexWrap="wrap">
            <Button size="small" onClick={() => request('start', installation.id)} disabled={(unavailable && !confirmedStopped) || pending(installation.id) || pending(null)}>Start</Button>
            <Button size="small" onClick={() => request('stop', installation.id)} disabled={pending(installation.id) || pending(null)}>Stop</Button>
            <Button size="small" onClick={() => request('restart', installation.id)} disabled={!installation.installed || unavailable || !installation.enabled || !status?.activation_requested || pending(installation.id) || pending(null)}>Restart</Button>
            <Button size="small" onClick={() => setDetail({ target: installation.id, view: 'inspect' })}>Inspect</Button>
            <Button size="small" onClick={() => setDetail({ target: installation.id, view: 'logs' })}>Logs</Button>
            <Button size="small" disabled={!installation.installed || !!installation.deferred_operation} onClick={() => onOperation('update', installation.id)}>Update</Button>
            <Button size="small" color="error" disabled={!installation.installed || !!installation.deferred_operation} onClick={() => onOperation('uninstall', installation.id)}>Uninstall</Button>
          </Stack>
        </Box>
      })}
      {!rows.some(row => row.installation.installed || row.installation.deferred_operation) && <Typography color="text.secondary">No installed MCPs or deferred candidates.</Typography>}
    </CardContent></Card>
    <Dialog open={confirmation !== null} onClose={() => !mutate.isPending && setConfirmation(null)}>
      <DialogTitle>Confirm lifecycle request</DialogTitle>
      <DialogContent>
        <Typography>{confirmation && hostActionLabel(confirmation.action)} {confirmation?.target || ''}</Typography>
        <Typography variant="body2" color="text.secondary">The Gateway worker executes this request. It does not change the Docker container lifecycle.</Typography>
        {mutate.error && <Alert severity="error">{mutate.error.message}</Alert>}
      </DialogContent>
      <DialogActions>
        <Button disabled={mutate.isPending} onClick={() => setConfirmation(null)}>Cancel</Button>
        <Button variant="contained" disabled={mutate.isPending} onClick={() => confirmation && mutate.mutate(confirmation)}>Confirm</Button>
      </DialogActions>
    </Dialog>
    <Dialog open={detail !== null} onClose={() => setDetail(null)} fullWidth maxWidth="md">
      <DialogTitle>{detail?.target} · {detail?.view}</DialogTitle>
      <DialogContent>
        {inspect.error && <Alert severity="error">{inspect.error.message}</Alert>}
        {inspect.isLoading && <Typography>Loading…</Typography>}
        {inspect.data && <Box component="pre" sx={{ fontSize: 12, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>
          {'logs' in inspect.data ? inspect.data.logs : JSON.stringify(inspect.data, null, 2)}
        </Box>}
      </DialogContent>
      <DialogActions><Button onClick={() => setDetail(null)}>Close</Button></DialogActions>
    </Dialog>
  </Stack>
}
