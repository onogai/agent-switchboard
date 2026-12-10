import { useState } from 'react'
import { useQuery, useQueryClient, useMutation } from '@tanstack/react-query'
import {
  Alert, Box, Button, Card, CardContent, Chip, Dialog, DialogActions, DialogContent,
  DialogTitle, MenuItem, Stack, Tab, Tabs, TextField, Typography,
} from '@mui/material'
import { adminApi, type HostOperation } from './adminApi'
import { HostRecipesPanel } from './HostRecipesPanel'

export function HostPage({ pinRequired }: { pinRequired: boolean }) {
  const client = useQueryClient()
  const [tab, setTab] = useState('installed')
  const [action, setAction] = useState('install')
  const [target, setTarget] = useState('')
  const [recipeId, setRecipeId] = useState('')
  const [review, setReview] = useState<HostOperation | null>(null)
  const recipes = useQuery({ queryKey: ['host-recipes'], queryFn: adminApi.hostRecipes, retry: false })
  const installed = useQuery({ queryKey: ['host-installed'], queryFn: adminApi.hostInstalled, retry: false, refetchInterval: 5000 })
  const operations = useQuery({ queryKey: ['host-operations'], queryFn: adminApi.hostOperations, retry: false, refetchInterval: 5000 })
  const refresh = () => {
    void client.invalidateQueries({ queryKey: ['host-installed'] })
    void client.invalidateQueries({ queryKey: ['host-operations'] })
  }
  const prepare = useMutation({
    mutationFn: () => adminApi.hostRequest({ action, target, ...(action === 'uninstall' ? {} : { recipe_id: recipeId }) }),
    onSuccess: op => { refresh(); setReview(op) },
  })
  const decision = useMutation({
    mutationFn: ({ op, approve }: { op: HostOperation; approve: boolean }) => adminApi.hostDecision(op, approve),
    onSuccess: () => { setReview(null); refresh() },
  })
  const error = installed.error || operations.error || recipes.error || prepare.error
  return <Stack spacing={2}>
    <Typography variant="h5">MCP Host</Typography>
    <Tabs value={tab} onChange={(_, value) => setTab(value)}>
      <Tab label="Installed" value="installed" />
      <Tab label="Recipes" value="recipes" />
    </Tabs>
    {error && <Alert severity="error">{error.message}</Alert>}
    {!pinRequired && <Alert severity="warning">Enable Manager PIN to approve or reject installation requests remotely. The local CLI remains available.</Alert>}
    {tab === 'recipes' ? <HostRecipesPanel recipes={recipes.data?.recipes || {}} /> : <>
      <Card><CardContent>
        <Typography variant="h6">Installed MCPs</Typography>
        {(installed.data?.installations || []).filter(row => row.installation.installed).map(({ installation, deployment }) =>
          <Stack key={installation.id} direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }} sx={{ py: 1 }}>
            <Typography fontWeight={600}>{installation.id}</Typography>
            <Chip size="small" label={installation.enabled ? 'Enabled intent' : 'Disabled intent'} />
            <Chip size="small" label={deployment?.gate_closed ? 'Deployment gated' : 'Gate open'} />
            <Typography variant="body2" sx={{ overflowWrap: 'anywhere', flex: 1 }}>{deployment?.committed_version || ''}</Typography>
            <Button onClick={() => { setTarget(installation.id); setAction('update') }}>Update</Button>
            <Button color="error" onClick={() => { setTarget(installation.id); setAction('uninstall') }}>Uninstall</Button>
          </Stack>)}
        {!installed.data?.installations.some(row => row.installation.installed) && <Typography color="text.secondary">No installed MCPs.</Typography>}
      </CardContent></Card>
      <Card><CardContent>
        <Stack spacing={2} component="form" onSubmit={event => { event.preventDefault(); prepare.mutate() }}>
          <Typography variant="h6">Prepare operation request</Typography>
          <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1}>
            <TextField select label="Operation" value={action} onChange={event => setAction(event.target.value)} sx={{ minWidth: 140 }}>
              <MenuItem value="install">Install</MenuItem><MenuItem value="update">Update</MenuItem><MenuItem value="uninstall">Uninstall</MenuItem>
            </TextField>
            <TextField label="Installation ID" value={target} onChange={event => setTarget(event.target.value)} required fullWidth />
            {action !== 'uninstall' && <TextField select label="Recipe" value={recipeId} onChange={event => setRecipeId(event.target.value)} required fullWidth>
              {Object.keys(recipes.data?.recipes || {}).map(id => <MenuItem key={id} value={id}>{id}</MenuItem>)}
            </TextField>}
            <Button type="submit" variant="contained" disabled={prepare.isPending || !/^[a-z][a-z0-9]{0,31}$/.test(target) || (action !== 'uninstall' && !recipeId)}>Prepare</Button>
          </Stack>
          <Typography variant="body2" color="text.secondary">Preparation creates an immutable request. No third-party code runs before human approval.</Typography>
        </Stack>
      </CardContent></Card>
      <Card><CardContent>
        <Typography variant="h6">Operation requests</Typography>
        {(operations.data?.operations || []).map(op => <Stack key={op.id} spacing={1} direction={{ xs: 'column', sm: 'row' }} alignItems={{ sm: 'center' }} sx={{ py: 1 }}>
          <Typography sx={{ flex: 1 }}>{op.action} · {op.target}</Typography>
          <Chip size="small" label={op.status} />
          <Typography variant="body2" color="text.secondary">{op.phase}</Typography>
          <Button onClick={() => { decision.reset(); setReview(op) }}>Inspect request</Button>
        </Stack>)}
        {!operations.data?.operations.length && <Typography color="text.secondary">No operation requests.</Typography>}
      </CardContent></Card>
    </>}
    <Dialog open={review !== null} onClose={() => !decision.isPending && setReview(null)} fullWidth maxWidth="md">
      {review && <>
        <DialogTitle>Review immutable operation</DialogTitle>
        <DialogContent>
          <Stack spacing={2}>
            <Typography>{review.action} · {review.target} · {review.status}</Typography>
            <Typography variant="body2" sx={{ overflowWrap: 'anywhere' }}>Digest: {review.digest}</Typography>
            {review.outcome && <Alert severity="info">{review.outcome}</Alert>}
            {review.status === 'pending' && <Alert severity="warning">Review the exact commit, commands, environment and warnings. Approval authorizes this snapshot only.</Alert>}
            <Box component="pre" sx={{ fontSize: 12, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', p: 2, bgcolor: 'action.hover', borderRadius: 1 }}>
              {JSON.stringify(review.snapshot, null, 2)}
            </Box>
            {decision.error && <Alert severity="error">{decision.error.message}</Alert>}
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button disabled={decision.isPending} onClick={() => setReview(null)}>Close</Button>
          {review.status === 'pending' && <>
            <Button color="error" disabled={!pinRequired || decision.isPending} onClick={() => decision.mutate({ op: review, approve: false })}>Reject request</Button>
            <Button variant="contained" disabled={!pinRequired || decision.isPending} onClick={() => decision.mutate({ op: review, approve: true })}>Approve exact plan</Button>
          </>}
        </DialogActions>
      </>}
    </Dialog>
  </Stack>
}
