import { useState } from 'react'
import { useQuery, useQueryClient, useMutation } from '@tanstack/react-query'
import { Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button, Chip, Dialog, DialogActions, DialogContent, DialogTitle, LinearProgress, MenuItem, Paper, Stack, Tab, Tabs, TextField, Typography } from '@mui/material'
import { AddRounded, ExpandMoreRounded } from '@mui/icons-material'
import { adminApi, type HostInstallation, type HostOperation, type HostRecipe } from './adminApi'
import { HostRecipesPanel } from './HostRecipesPanel'
import { HostInstalledPanel } from './HostInstalledPanel'
import { HostIdentity, HostRawDetails, hostListSx, hostRowSx, hostHeaderSx } from './HostPresentation'
import { managerPageSx, managerTabsSx } from './adminLayout'
import { hostActionLabel, hostOperationLabel, hostPhaseLabel, hostRequestLabel } from './hostLabels'
import { isOpenOperation, pendingOperation, recipeName, recipeText, runtimeAccepting, validHostId, visibleInstallation } from './hostViewModel'
import { tx } from './i18n'

type Draft = { action: 'install' | 'update' | 'uninstall'; target: string; recipeId: string; installed?: HostInstallation }
const retainText = 'Uninstall removes the running application but retains persistent data, Registry identity, contracts and grants. It is not a full data deletion.'
const operationError = (error: Error) => error.message.includes('Host identity conflicts with an existing source')
  ? tx('This installation ID belongs to an existing MCP or add-on. Choose a different installation ID; the existing source will not change.')
  : error.message

function OperationRow({ op, onReview }: { op: HostOperation; onReview: (op: HostOperation) => void }) {
  return <Stack direction={{ xs: 'column', sm: 'row' }} spacing={1} alignItems={{ sm: 'center' }} sx={hostRowSx}>
    <Box sx={{ flex: 1, minWidth: 0, overflowWrap: 'anywhere' }}>
      <Typography variant="body2" fontWeight={600}>{hostActionLabel(op.action)} · {op.target}</Typography>
      <Typography variant="caption" color={op.status === 'failed' ? 'error.main' : 'text.secondary'}>{op.outcome || hostPhaseLabel(op.phase)}</Typography>
    </Box>
    <Stack direction="row" spacing={1} alignItems="center" useFlexGap flexWrap="wrap">
      <Chip size="small" variant="outlined" color={op.status === 'failed' ? 'error' : op.status === 'pending' || op.status === 'deferred' ? 'warning' : 'default'} label={hostOperationLabel(op)} />
      {op.current_deployment_gate === 'closed' && op.action !== 'uninstall' && <Chip size="small" label="Deployment gated" variant="outlined" />}
      <Button size="small" onClick={() => onReview(op)}>{op.status === 'pending' ? 'Review' : 'Details'}</Button>
    </Stack>
  </Stack>
}

export function HostPage({ pinRequired }: { pinRequired: boolean }) {
  const client = useQueryClient()
  const [tab, setTab] = useState('installed')
  const [draft, setDraft] = useState<Draft | null>(null)
  const [review, setReview] = useState<HostOperation | null>(null)
  const [activityTarget, setActivityTarget] = useState<string | null>(null)
  const recipes = useQuery({ queryKey: ['host-recipes'], queryFn: adminApi.hostRecipes, retry: false, refetchInterval: 10000 })
  const installed = useQuery({ queryKey: ['host-installed'], queryFn: adminApi.hostInstalled, retry: false, refetchInterval: 5000 })
  const operations = useQuery({ queryKey: ['host-operations'], queryFn: adminApi.hostOperations, retry: false, refetchInterval: 5000 })
  const runtime = useQuery({ queryKey: ['host-runtime'], queryFn: adminApi.hostRuntime, retry: false, refetchInterval: 5000 })
  const journal = operations.data?.operations || []
  const catalog = recipes.data?.recipes || {}
  const openOperations = journal.filter(isOpenOperation)
  const refresh = async () => { await Promise.all(['host-installed', 'host-operations', 'host-runtime'].map(key => client.invalidateQueries({ queryKey: [key] }))) }
  const openReview = (op: HostOperation) => { decision.reset(); setDraft(null); setReview(op) }
  const prepare = useMutation({
    mutationFn: (input: Draft) => adminApi.hostRequest({ action: input.action, target: input.target, ...(input.action === 'uninstall' ? {} : { recipe_id: input.recipeId }) }),
    onSuccess: op => { openReview(op); void refresh() },
    onError: async () => { await refresh() },
  })
  const decision = useMutation({
    mutationFn: ({ op, approve }: { op: HostOperation; approve: boolean }) => adminApi.hostDecision(op, approve),
    onSuccess: op => { setReview(op); void refresh() },
    onError: async (_, { op }) => { await Promise.all([refresh(), client.invalidateQueries({ queryKey: ['host-operation', op.id] })]) },
  })
  const reviewQuery = useQuery({ queryKey: ['host-operation', review?.id], queryFn: () => adminApi.hostOperation(review!.id), enabled: !!review, retry: false, refetchInterval: 3000 })
  const currentReview = review && (reviewQuery.data?.id === review.id && reviewQuery.data.digest === review.digest ? reviewQuery.data : review)
  // Never replace a just-returned decision with an older pending response.
  const shown = review && currentReview?.status === 'pending' && review.status !== 'pending' ? review : currentReview
  const reviewVerified = !!review && reviewQuery.data?.id === review.id && reviewQuery.data.digest === review.digest
  const approvalBlocked = runtime.data?.physical_execution_permitted === false || (shown?.action !== 'uninstall' && !runtimeAccepting(runtime.data))
  const canInstall = runtimeAccepting(runtime.data) && !runtime.error && !operations.error && !installed.error
  const openInstall = (id = '') => {
    prepare.reset()
    setDraft({ action: 'install', recipeId: id, target: id })
  }
  const openRow = (action: 'update' | 'uninstall', row: HostInstallation) => {
    prepare.reset()
    setDraft({ action, target: row.installation.id, installed: row,
      recipeId: action === 'update' && row.recipe_id && Object.hasOwn(catalog, row.recipe_id) ? row.recipe_id : '' })
  }
  const viewActivity = (target: string | null = null) => { setActivityTarget(target); setTab('activity') }
  const draftRecipe = draft?.recipeId ? catalog[draft.recipeId] : undefined
  const existing = draft && pendingOperation(journal, draft.target)
  const occupied = draft?.action === 'install' && installed.data?.installations.some(row => row.installation.id === draft.target && visibleInstallation(row))
  const error = installed.error || operations.error || recipes.error || runtime.error
  const loading = installed.isLoading || operations.isLoading || recipes.isLoading || runtime.isLoading
  const reviewRecipe = shown?.action === 'uninstall' ? shown.snapshot.plan?.installed_recipe as HostRecipe | undefined : shown?.snapshot.recipe
  const hasCatalog = Object.keys(catalog).length > 0
  return <Stack spacing={1.5} sx={managerPageSx}>
    <Stack direction={{xs:'column',sm:'row'}} alignItems={{xs:'stretch',sm:'center'}} gap={{xs:0.5,sm:2}} sx={{minWidth:0}}>
      <Typography variant="h5" fontWeight={750}>MCP Host</Typography>
      <Tabs sx={managerTabsSx} value={tab} onChange={(_, value) => { setTab(value); setActivityTarget(null) }} variant="scrollable" scrollButtons="auto">
      <Tab label="Installed" value="installed" />
      <Tab label="Recipes" value="recipes" />
      <Tab label={openOperations.length ? tx('Activity') + ' (' + openOperations.length + ')' : tx('Activity')} value="activity" />
      </Tabs>
      <Box sx={{flex:1}}/>
      <Button size="small" variant="contained" startIcon={<AddRounded />} disabled={!canInstall || loading} onClick={() => openInstall()} sx={{alignSelf:{xs:'flex-start',sm:'center'}}}>Install MCP</Button>
    </Stack>
    {loading && <LinearProgress />}
    {error && <Alert severity="error">{error.message}</Alert>}
    {!pinRequired && <Alert severity="warning">Enable Manager PIN to approve or reject installation requests remotely. The local CLI remains available.</Alert>}
    {!canInstall && !loading && <Typography variant="body2" color="text.secondary">Enable the Host runtime before installing or updating MCPs.</Typography>}
    {tab !== 'activity' && openOperations.length > 0 && <Paper variant="outlined" sx={hostListSx}>
      <Stack direction="row" alignItems="center" spacing={1} sx={hostHeaderSx}>
        <Typography variant="caption" fontWeight={600} sx={{ flex: 1 }}>Outstanding requests</Typography><Button size="small" onClick={() => viewActivity()}>Activity</Button>
      </Stack>
      {openOperations.map(op => <OperationRow key={op.id} op={op} onReview={openReview} />)}
    </Paper>}
    {tab === 'installed' && !installed.isLoading && <HostInstalledPanel rows={installed.data?.installations || []} operations={journal} runtime={runtime.error || installed.error || operations.error ? undefined : runtime.data} onOperation={openRow} onReview={openReview} onActivity={viewActivity} />}
    {tab === 'recipes' && !recipes.isLoading && <HostRecipesPanel recipes={catalog} onInstall={openInstall} installEnabled={canInstall} />}
    {tab === 'activity' && <Stack spacing={1.5}>
      {activityTarget && <Chip label={activityTarget} onDelete={() => setActivityTarget(null)} />}
      <Paper variant="outlined" sx={hostListSx}>
        <Box sx={hostHeaderSx}><Typography variant="caption" fontWeight={600}>Operation requests</Typography></Box>
        {journal.filter(op => !activityTarget || op.target === activityTarget).map(op => <OperationRow key={op.id} op={op} onReview={openReview} />)}
        {!journal.some(op => !activityTarget || op.target === activityTarget) && <Typography color="text.secondary" sx={{p:1.5}}>No operation requests.</Typography>}
      </Paper>
      <Paper variant="outlined" sx={hostListSx}>
        <Box sx={hostHeaderSx}><Typography variant="caption" fontWeight={600}>Lifecycle requests</Typography></Box>
        {runtime.data?.requests.filter(r => !activityTarget || r.target === activityTarget).map(r =>
          <Stack key={r.id} direction={{ xs: 'column', sm: 'row' }} spacing={1} sx={hostRowSx}>
            <Box sx={{ flex: 1, overflowWrap: 'anywhere' }}><Typography>{hostActionLabel(r.action)}{r.target ? ' · ' + r.target : ''}</Typography>
              <Typography variant="caption" color={r.status === 'failed' ? 'error.main' : 'text.secondary'}>{r.outcome}</Typography></Box>
            <Chip size="small" variant="outlined" label={hostRequestLabel(r.status)} color={r.status === 'failed' ? 'error' : 'default'} />
          </Stack>)}
        {!runtime.data?.requests.some(r => !activityTarget || r.target === activityTarget) && <Typography color="text.secondary" sx={{p:1.5}}>No lifecycle requests.</Typography>}
      </Paper>
    </Stack>}
    <Dialog open={draft !== null} onClose={() => !prepare.isPending && setDraft(null)} fullWidth maxWidth="sm">
      {draft && <>
        <DialogTitle>{draft.action === 'install' ? tx('Install MCP') : hostActionLabel(draft.action) + ' · ' + draft.target}</DialogTitle>
        <DialogContent>
          <Stack spacing={2} sx={{ pt: 1 }}>
            {draft.action === 'uninstall' ? <>
              <HostIdentity id={draft.target} recipe={draft.installed?.recipe} />
              <Alert severity="warning">{tx(retainText)}</Alert>
            </> : <>
              {draft.action === 'update' && <Paper variant="outlined" sx={{ p: 1.5 }}>
                <HostIdentity id={draft.target} recipe={draft.installed?.recipe} />
                <Typography variant="caption" color="text.secondary" sx={{ overflowWrap: 'anywhere' }}>Current commit: {draft.installed?.commit || '—'}</Typography>
                {draft.installed?.recipe_id && <Typography variant="caption" display="block">Recipe: {draft.installed.recipe_id}</Typography>}
                {!draft.installed?.recipe_id && <Typography variant="caption" display="block">The original saved recipe is unknown. Select the intended recipe explicitly.</Typography>}
              </Paper>}
              {!hasCatalog ? <Alert severity="info" action={<Button onClick={() => { setDraft(null); setTab('recipes') }}>Recipes</Button>}>Import or create a recipe first.</Alert> : <>
                <TextField select label="Recipe" value={draftRecipe ? draft.recipeId : ''} disabled={prepare.isPending} onChange={event => {
                  const recipeId = event.target.value
                  setDraft({ ...draft, recipeId, target: draft.action === 'install' && (!draft.target || draft.target === draft.recipeId) ? recipeId : draft.target })
                  prepare.reset()
                }}>
                  <MenuItem value="" disabled>Choose a recipe</MenuItem>
                  {Object.entries(catalog).map(([id, recipe]) => <MenuItem key={id} value={id}>{recipeName(recipe, id)}{recipeName(recipe, id) !== id ? ' · ' + id : ''}</MenuItem>)}
                </TextField>
                {draftRecipe && <Paper variant="outlined" sx={{ p: 1.5 }}>
                  <HostIdentity id={draft.recipeId} recipe={draftRecipe} description />
                  <Typography variant="body2" color="text.secondary" sx={{ overflowWrap: 'anywhere', mt: 1 }}>{recipeText(draftRecipe, 'repository')}</Typography>
                  <Typography variant="caption" color="text.secondary" sx={{ overflowWrap: 'anywhere' }}>Pinned commit: {recipeText(draftRecipe, 'commit')}</Typography>
                </Paper>}
              </>}
              {draft.action === 'install' && <TextField label="Installation ID" value={draft.target} disabled={prepare.isPending} onChange={event => { setDraft({ ...draft, target: event.target.value }); prepare.reset() }} error={!!occupied || (!!draft.target && !validHostId(draft.target))} helperText={occupied ? 'Already installed. Choose a different ID.' : 'Unique Registry source ID. You may change the suggested ID.'} />}
            </>}
            {existing && <Alert severity="warning" action={<Button onClick={() => openReview(existing)}>Review</Button>}>This installation already has an outstanding request.</Alert>}
            {prepare.error && <Alert severity="error">{operationError(prepare.error)}</Alert>}
            <Typography variant="body2" color="text.secondary">Review creates an immutable request. No third-party code runs before explicit approval.</Typography>
          </Stack>
        </DialogContent>
        <DialogActions>
          <Button disabled={prepare.isPending} onClick={() => setDraft(null)}>Cancel</Button>
          <Button variant="contained" color={draft.action === 'uninstall' ? 'error' : 'primary'} disabled={prepare.isPending || operations.isFetching || !!existing || !!occupied || !validHostId(draft.target) || !!operations.error || (draft.action !== 'uninstall' && (!draftRecipe || !canInstall))} onClick={() => prepare.mutate(draft)}>{prepare.isPending ? 'Preparing…' : 'Review plan'}</Button>
        </DialogActions>
      </>}
    </Dialog>
    <Dialog open={!!shown} onClose={() => !decision.isPending && setReview(null)} fullWidth maxWidth="sm">
      {shown && <>
        <DialogTitle>{hostActionLabel(shown.action)} · {shown.target}</DialogTitle>
        <DialogContent>
          <Stack spacing={1.5} sx={{ pt: 1 }}>
            <HostIdentity id={shown.target} recipe={reviewRecipe} />
            <Box><Chip size="small" label={hostOperationLabel(shown)} /><Typography variant="body2" color="text.secondary" sx={{ mt: .5 }}>{hostPhaseLabel(shown.phase)}</Typography></Box>
            {(shown.status === 'approved' || shown.status === 'running') && <LinearProgress />}
            {reviewRecipe && <Box sx={{ overflowWrap: 'anywhere' }}>
              <Typography variant="body2">{recipeText(reviewRecipe, 'repository')}</Typography>
              <Typography variant="caption" color="text.secondary">Pinned commit: {recipeText(reviewRecipe, 'commit')}</Typography>
            </Box>}
            {shown.action === 'uninstall' ? <Alert severity="warning">{tx(retainText)}</Alert> : shown.status === 'pending' && <Alert severity="warning">This runs third-party code and its dependencies. Review commands, environment and warnings before approving.</Alert>}
            {Array.isArray(shown.snapshot.plan?.warnings) && shown.snapshot.plan.warnings.map((warning, index) => <Alert key={index} severity="warning">{String(warning)}</Alert>)}
            {shown.action !== 'uninstall' && shown.current_deployment_gate === 'closed' && <Alert severity="warning">Deployment committed; Registry gate closed. This does not establish MCP readiness.</Alert>}
            {shown.status === 'deferred' && <Alert severity="warning">Waiting for activation. Use Start on the installation when the runtime is active.</Alert>}
            {shown.outcome && <Alert severity={shown.status === 'failed' ? 'error' : 'info'}>{shown.outcome}</Alert>}
            {shown.status === 'pending' && approvalBlocked && <Alert severity="warning">Approval requires a permitted Host start and, for installation or update, active runtime.</Alert>}
            {shown.status === 'pending' && (shown.decision_current === false ? <Alert severity="warning">This request is stale and cannot execute. Create a new request for the current installation.</Alert> : <Typography variant="body2" color="text.secondary">Approval authorizes only this exact snapshot. Closing leaves the request pending in Activity.</Typography>)}
            <Accordion variant="outlined" disableGutters><AccordionSummary expandIcon={<ExpandMoreRounded />}>Technical plan and digest</AccordionSummary><AccordionDetails>
              <Typography variant="caption" sx={{ overflowWrap: 'anywhere' }}>Digest: {shown.digest}</Typography>
              <HostRawDetails value={shown.snapshot} />
            </AccordionDetails></Accordion>
            {reviewQuery.error && <Alert severity="error">{reviewQuery.error.message}</Alert>}
            {decision.error && <Alert severity="error">{decision.error.message}</Alert>}
          </Stack>
        </DialogContent>
        <DialogActions sx={{ flexWrap: 'wrap' }}>
          <Button disabled={decision.isPending} onClick={() => setReview(null)}>{shown.status === 'pending' ? 'Review later' : 'Close'}</Button>
          {shown.status === 'pending' && shown.decision_current !== false && <>
            <Button color="error" disabled={!pinRequired || !reviewVerified || decision.isPending || reviewQuery.isFetching || !!reviewQuery.error} onClick={() => decision.mutate({ op: shown, approve: false })}>Reject request</Button>
            <Button variant="contained" color={shown.action === 'uninstall' ? 'error' : 'primary'} disabled={!pinRequired || !reviewVerified || approvalBlocked || decision.isPending || reviewQuery.isFetching || !!reviewQuery.error} onClick={() => decision.mutate({ op: shown, approve: true })}>Approve exact plan</Button>
          </>}
        </DialogActions>
      </>}
    </Dialog>
  </Stack>
}
