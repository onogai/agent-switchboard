import { useState } from 'react'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, IconButton, Menu, MenuItem, Paper, Stack, Typography } from '@mui/material'
import { MoreHorizRounded } from '@mui/icons-material'
import { adminApi, type HostInstallation, type HostLifecycleAction, type HostOperation, type HostRuntimeStatus } from './adminApi'
import { HostIdentity, HostRawDetails, hostListSx, hostRowSx, hostHeaderSx } from './HostPresentation'
import { hostActionLabel, hostRequestLabel, hostRuntimeLabel } from './hostLabels'
import { confirmedStopped, installationActions, installationStatus, pendingLifecycle, pendingOperation, visibleInstallation } from './hostViewModel'
import { tx } from './i18n'

type Lifecycle = { action: HostLifecycleAction; target?: string }
export function HostInstalledPanel({ rows, operations, runtime, onOperation, onReview, onActivity }: {
  rows: HostInstallation[]; operations: HostOperation[]; runtime?: HostRuntimeStatus
  onOperation: (action: 'update' | 'uninstall', row: HostInstallation) => void
  onReview: (op: HostOperation) => void
  onActivity: (id: string) => void
}) {
  const client = useQueryClient()
  const [detail, setDetail] = useState<{ target: string; view: 'inspect' | 'logs' } | null>(null)
  const [menu, setMenu] = useState<{ anchor: HTMLElement; id: string } | null>(null)
  const [confirmation, setConfirmation] = useState<Lifecycle | null>(null)
  const [submitted, setSubmitted] = useState<Lifecycle | null>(null)
  const inspect = useQuery({ queryKey: ['host-detail', detail?.target, detail?.view], enabled: detail !== null,
    queryFn: async () => detail!.view === 'logs' ? adminApi.hostLogs(detail!.target) : adminApi.hostInspectInstallation(detail!.target), retry: false })
  const mutate = useMutation({
    mutationFn: ({ action, target }: Lifecycle) => adminApi.hostLifecycle(action, target),
    onSuccess: (_, input) => {
      setSubmitted(input)
      setConfirmation(null)
      void client.invalidateQueries({ queryKey: ['host-runtime'] })
      void client.invalidateQueries({ queryKey: ['host-installed'] })
      void client.invalidateQueries({ queryKey: ['host-operations'] })
    },
  })
  const request = (action: HostLifecycleAction, target?: string) => {
    setMenu(null)
    mutate.reset()
    setConfirmation({ action, target })
  }
  const global = pendingLifecycle(runtime, null)
  const unavailable = !runtime?.observed.reachable
  const stopped = confirmedStopped(runtime)
  const active = runtime?.activation_requested || runtime?.observed.phase === 'active'
  const globalAction = active ? 'disable' : 'enable'
  const visible = rows.filter(visibleInstallation)
  const selected = visible.find(row => row.installation.id === menu?.id)
  const actions = selected && installationActions(selected, runtime, operations)
  const selectedPrimary = selected && pendingOperation(operations, selected.installation.id)?.status !== 'pending' ? actions?.start ? 'start' : actions?.stop ? 'stop' : null : null
  const lifecycleNotice = (target: string | null) => {
    const latest = runtime?.requests.find(r => r.target === target)
    if (latest?.status === 'failed' || latest?.status === 'cancelled') return <Typography variant="caption" color="error.main" sx={{ overflowWrap: 'anywhere' }}>{hostActionLabel(latest.action)}: {latest.outcome || hostRequestLabel(latest.status)}</Typography>
    if (latest && (latest.status === 'queued' || latest.status === 'running')) return <Typography variant="caption" color="text.secondary">{hostActionLabel(latest.action)} · {hostRequestLabel(latest.status)}</Typography>
    if (submitted && (submitted.target || null) === target && !latest) return <Typography variant="caption" color="text.secondary">Request submitted.</Typography>
    return null
  }
  return <Stack spacing={1.5} sx={{minWidth:0}}>
    <Paper variant="outlined" sx={{ px:1.5, py:0.75 }}>
      <Stack direction="row" spacing={1} alignItems="center" useFlexGap flexWrap="wrap">
        <Typography variant="body2" fontWeight={700} sx={{ flex: 1 }}>Runtime</Typography>
        <Chip size="small" label={stopped ? tx('Container stopped') : global ? hostActionLabel(global.action) + ' · ' + hostRequestLabel(global.status) : hostRuntimeLabel(runtime?.observed.phase || 'unavailable')} color={runtime?.observed.phase === 'active' && !global ? 'success' : 'default'} variant="outlined" />
        {runtime && <Button size="small" variant="outlined" onClick={() => request(globalAction)} disabled={!!global || mutate.isPending || (unavailable && !stopped && globalAction === 'enable')}>{hostActionLabel(globalAction)}</Button>}
      </Stack>
      {stopped ? <Typography variant="body2" color="text.secondary">Container last confirmed stopped. Use ./switchboard host start.</Typography>
        : unavailable && <Typography variant="body2" color="warning.main">Host unavailable. Check container status with the local host CLI.</Typography>}
      {lifecycleNotice(null)}
    </Paper>
    <Paper variant="outlined" sx={hostListSx}>
      <Box sx={{...hostHeaderSx,display:{xs:"none",sm:"grid"},gridTemplateColumns:"minmax(0, 1fr) 156px 116px",alignItems:"center",gap:1}}>
        <Typography variant="caption" fontWeight={600}>{tx("Installed MCPs")}</Typography><Typography variant="caption" fontWeight={600}>{tx("Status")}</Typography><Typography variant="caption" fontWeight={600} textAlign="right">{tx("Actions")}</Typography>
      </Box>
      {visible.map(row => {
        const id = row.installation.id
        const status = installationStatus(row, runtime, operations)
        const available = installationActions(row, runtime, operations)
        const op = pendingOperation(operations, id)
        const primary = available.start ? 'start' : available.stop ? 'stop' : null
        return <Box key={id} data-testid={'host-installed-' + id} sx={hostRowSx}>
          <Box sx={{display:"grid",gridTemplateColumns:{xs:"minmax(0,1fr) minmax(0,auto)",sm:"minmax(0,1fr) 156px 116px"},alignItems:"center",gap:1,minWidth:0}}>
            <Box sx={{minWidth:0}}><HostIdentity id={id} recipe={row.recipe} /></Box>
            <Box sx={{minWidth:0,justifySelf:{xs:"end",sm:"start"}}}><Chip size="small" variant="outlined" label={tx(status.label)} color={status.color} sx={{maxWidth:"100%",height:"auto",minHeight:24,"& .MuiChip-label":{whiteSpace:"normal",py:0.25}}} /></Box>
            <Stack direction="row" spacing={.5} useFlexGap flexWrap="wrap" alignItems="center" justifyContent="flex-end" sx={{gridColumn:{xs:"1 / -1",sm:"auto"}}}>
              {op?.status === 'pending' ? <Button size="small" onClick={() => onReview(op)}>Review</Button>
                : primary && <Button size="small" disabled={mutate.isPending} onClick={() => request(primary, id)}>{hostActionLabel(primary)}</Button>}
              <IconButton aria-label={tx('More actions') + ': ' + id} size="small" onClick={event => setMenu({ anchor: event.currentTarget, id })}><MoreHorizRounded /></IconButton>
            </Stack>
          </Box>
          {status.reason && <Typography variant="caption" color="text.secondary" sx={{ display: 'block', overflowWrap: 'anywhere', ml: { sm: 4 } }}>{tx(status.reason)}</Typography>}
          {lifecycleNotice(id)}
          {operations.find(item => item.target === id)?.status === 'failed' && <Typography variant="caption" color="error.main" sx={{ display: 'block', overflowWrap: 'anywhere' }}>{operations.find(item => item.target === id)?.outcome || tx('Operation failed')}</Typography>}
        </Box>
      })}
      {!visible.length && <Box sx={{ p: 3, textAlign: 'center' }}><Typography color="text.secondary">No installed MCPs. Choose a recipe to get started.</Typography></Box>}
    </Paper>
    <Menu anchorEl={menu?.anchor} open={!!selected} onClose={() => setMenu(null)}>
      {selected && actions && [
        ...(['start', 'stop', 'restart'] as const).filter(a => actions[a] && a !== selectedPrimary).map(a => <MenuItem key={a} disabled={mutate.isPending} onClick={() => request(a, selected.installation.id)}>{hostActionLabel(a)}</MenuItem>),
        <MenuItem key="update" disabled={!actions.update} onClick={() => { setMenu(null); onOperation('update', selected) }}>Update</MenuItem>,
        <MenuItem key="uninstall" disabled={!actions.uninstall} onClick={() => { setMenu(null); onOperation('uninstall', selected) }}>Uninstall</MenuItem>,
        <MenuItem key="inspect" onClick={() => { setMenu(null); setDetail({ target: selected.installation.id, view: 'inspect' }) }}>Details</MenuItem>,
        <MenuItem key="logs" onClick={() => { setMenu(null); setDetail({ target: selected.installation.id, view: 'logs' }) }}>Logs</MenuItem>,
        <MenuItem key="history" onClick={() => { setMenu(null); onActivity(selected.installation.id) }}>Activity</MenuItem>,
      ]}
    </Menu>
    <Dialog open={confirmation !== null} onClose={() => !mutate.isPending && setConfirmation(null)} fullWidth maxWidth="xs">
      <DialogTitle>{confirmation && hostActionLabel(confirmation.action)} {confirmation?.target || ''}</DialogTitle>
      <DialogContent>
        <Typography variant="body2" color="text.secondary">{confirmation?.action === 'disable' ? tx('This stops hosted MCPs and retains their individual activation settings.') : tx('The runtime will apply this request and report the result in Activity.')}</Typography>
        {mutate.error && <Alert severity="error" sx={{ mt: 1 }}>{mutate.error.message}</Alert>}
      </DialogContent>
      <DialogActions>
        <Button disabled={mutate.isPending} onClick={() => setConfirmation(null)}>Cancel</Button>
        <Button variant="contained" disabled={mutate.isPending} onClick={() => confirmation && mutate.mutate(confirmation)}>{mutate.isPending ? 'Submitting…' : 'Confirm'}</Button>
      </DialogActions>
    </Dialog>
    <Dialog open={detail !== null} onClose={() => setDetail(null)} fullWidth maxWidth="md">
      <DialogTitle>{detail?.target} · {detail?.view === 'logs' ? tx('Logs') : tx('Details')}</DialogTitle>
      <DialogContent>
        {inspect.error && <Alert severity="error">{inspect.error.message}</Alert>}
        {inspect.isLoading && <Typography>Loading…</Typography>}
        {inspect.data && <HostRawDetails value={'logs' in inspect.data ? inspect.data.logs : { ...inspect.data, runtime: runtime?.observed.processes.find(p => p.id === detail?.target) }} />}
      </DialogContent>
      <DialogActions><Button onClick={() => setDetail(null)}>Close</Button></DialogActions>
    </Dialog>
  </Stack>
}
