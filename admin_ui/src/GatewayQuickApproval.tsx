import { useEffect, useState } from 'react'
import {
  Alert, Box, Button, Checkbox, CircularProgress, Dialog, DialogActions,
  DialogContent, DialogTitle, Divider, FormControlLabel, Stack, Typography,
} from '@mui/material'
import { tx } from './i18n'
import { adminApi, type BulkPreview, type GatewayProfile, type GatewayTool } from './adminApi'
import { initialApprovalProfiles, quickApprovalRequest } from './quickApprovalModel'
import { approvalChanges, approvalDescription, observedContract } from './toolDetailsModel'

type Props = {
  tool: GatewayTool
  sourceLabel: string
  profiles: GatewayProfile[]
  initialProfile: string | null
  onClose: () => void
  onApplied: () => void
  onOpenDetails: (tool: GatewayTool) => void
}

const changeLabel = (change: string) => {
  const separator = change.indexOf(': ')
  return separator < 0 ? tx(change) : tx(change.slice(0, separator) + ': {name}', { name: change.slice(separator + 2) })
}

export function GatewayQuickApproval({ tool: initialTool, sourceLabel, profiles, initialProfile, onClose, onApplied, onOpenDetails }: Props) {
  const [tool, setTool] = useState(initialTool)
  const changes = approvalChanges(tool)
  const [extraProfiles, setExtraProfiles] = useState(() =>
    initialApprovalProfiles(initialProfile, profiles.filter(profile => profile.enabled).map(profile => profile.id)))
  const [adoptChoice, setAdoptChoice] = useState<boolean | null>(null)
  const adopt = adoptChoice ?? changes.length > 0
  const [details, setDetails] = useState(false)
  const [prepared, setPrepared] = useState<{ key: string; result: BulkPreview } | null>(null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [attempt, setAttempt] = useState(0)
  const request = quickApprovalRequest(tool, extraProfiles, profiles.filter(profile => profile.enabled).map(profile => profile.id), adopt)
  const key = JSON.stringify(request)
  const preview = prepared?.key === key ? prepared.result : null
  const loading = !preview && !error

  // Prepare the existing atomic server operation automatically. Changing a
  // checkbox invalidates its snapshot; only Approve applies anything.
  useEffect(() => {
    let cancelled = false
    setPrepared(null)
    setError('')
    adminApi.bulkPreview({ ...JSON.parse(key), include_review_tool: true }).then(result => {
      if (cancelled) return
      if (!result.review_tool || result.review_tool.id !== initialTool.id) {
        setError(tx('Could not load current tool details.'))
        return
      }
      // The tool view and snapshot come from the same Registry read.
      // A changed default or existing grant may produce a new request key;
      // in that case the next preview must finish before Approve is enabled.
      setTool(result.review_tool)
      setPrepared({ key, result })
    }).catch(failure => {
      if (!cancelled) setError(failure instanceof Error ? failure.message : String(failure))
    })
    return () => { cancelled = true }
  }, [key, attempt, initialTool.id])

  const apply = async () => {
    if (!preview || tool.status !== 'review' || preview.counts.blocked || !preview.counts.will_change || busy) return
    setBusy(true); setError('')
    try {
      await adminApi.bulkApply({ ...request, snapshot: preview.snapshot, confirm: true })
      onApplied()
    } catch (failure) {
      setPrepared(null)
      setError(failure instanceof Error ? failure.message : String(failure))
    } finally { setBusy(false) }
  }

  const observed = observedContract(tool)
  const safety = preview?.review_safety
  const { description: reviewDescription, differs: descriptionDiffers } = approvalDescription(tool)
  const description = reviewDescription || tx('No description provided.')
  const summary = description.split(/\n\s*\n/)[0]
  const granted = profiles.some(profile => profile.enabled &&
    (tool.grants.includes(profile.id) || request.profiles.includes(profile.id)))
  const updating = changes.length > 0
  const close = () => { if (!busy) onClose() }

  return <Dialog open onClose={close} fullWidth maxWidth="sm">
    <DialogTitle>{updating ? 'Tool update' : 'Approve tool'}</DialogTitle>
    <DialogContent>
      <Stack spacing={2} sx={{ pt: 0.5 }}>
        <Box>
          <Typography variant="h6" fontWeight={750} sx={{ overflowWrap: 'anywhere' }}>{tool.public_name}</Typography>
          <Typography variant="caption" color="text.secondary">{sourceLabel}</Typography>
          <Typography variant="body2" sx={{ mt: 1, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{summary}</Typography>
          {descriptionDiffers && <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 0.5 }}>
            Upstream description differs. The public description will be preserved.
          </Typography>}
          <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
            {safety === 'read_only' ? tx('Declared read-only by both contracts') :
              safety === 'destructive' ? tx('May perform destructive actions') :
              safety === 'state_changing' ? tx('May change state') :
              safety === 'unknown' ? tx('Read-only behaviour not declared') : ''}
          </Typography>
          {preview?.review_tool?.effects && preview.review_tool.effective_effects === undefined &&
            <Typography variant="caption" color="text.secondary">{tx('Operator effects:')} {preview.review_tool.effects}</Typography>}
        </Box>
        {updating && <Box>
          <Typography variant="subtitle2" fontWeight={700}>What's changed</Typography>
          <Box component="ul" sx={{ pl: 2.5, my: 0.5 }}>
            {changes.slice(0, 8).map(change => <Typography component="li" key={change} variant="body2" sx={{ overflowWrap: 'anywhere' }}>{changeLabel(change)}</Typography>)}
            {changes.length > 8 && <Typography component="li" variant="body2">{tx('And {count} more changes', { count: changes.length - 8 })}</Typography>}
          </Box>
          {!request.adopt_observed && <Typography variant="caption" color="text.secondary">Keeping the current public contract.</Typography>}
        </Box>}
        <Divider />
        <Box>
          <Typography variant="subtitle2" fontWeight={700}>Enable for profiles</Typography>
          {profiles.map(profile => {
            const existing = tool.grants.includes(profile.id)
            return <FormControlLabel key={profile.id} sx={{ display: 'flex', ml: 0 }}
              label={profile.label + (!profile.enabled ? tx(' · disabled') : '')}
              control={<Checkbox size="small" checked={existing || extraProfiles.includes(profile.id)}
                disabled={busy || existing || !profile.enabled}
                onChange={event => setExtraProfiles(current => event.target.checked
                  ? [...current, profile.id] : current.filter(id => id !== profile.id))} />} />
          })}
          <Typography variant="caption" color="text.secondary">
            {!granted ? 'Without profile access, agents cannot use this tool.' :
              updating || tool.grants.length > 0 ? 'Existing profile access will be preserved.' : 'Selected grants will be saved with approval; execution remains subject to Registry eligibility.'}
          </Typography>
        </Box>
        {details && <Stack spacing={1.5}>
          <Divider />
          <Typography variant="subtitle2" fontWeight={700}>Technical details</Typography>
          {description !== summary && <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{description}</Typography>}
          {descriptionDiffers && <Box>
            <Typography variant="subtitle2">Current public description</Typography>
            <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{tool.description}</Typography>
          </Box>}
          {updating && !tool.parent_id && <FormControlLabel label="Use the updated upstream contract"
            control={<Checkbox checked={adopt} disabled={busy} onChange={event => setAdoptChoice(event.target.checked)} />} />}
          {changes.length > 8 && <Box component="ul" sx={{ pl: 2.5, my: 0 }}>{changes.slice(8).map(change =>
            <Typography key={change} component="li" variant="body2">{changeLabel(change)}</Typography>)}</Box>}
          {(['input_schema', 'output_schema', 'annotations'] as const).map(field => <Box key={field} component="details">
            <Box component="summary" sx={{ cursor: 'pointer' }}>{field === 'input_schema' ? 'Request parameters' : field === 'output_schema' ? 'Response format' : 'MCP annotations'}</Box>
            <Box component="pre" sx={{ fontSize: 12, whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', maxHeight: 280, overflow: 'auto' }}>
              {JSON.stringify({ current: tool[field], upstream: observed[field] }, null, 2)}
            </Box>
          </Box>)}
          <Button size="small" sx={{ alignSelf: 'flex-start' }} disabled={busy || loading || !preview} onClick={() => onOpenDetails(tool)}>Open advanced editor</Button>
        </Stack>}
        {tool.status !== 'review' && <Alert severity="info">This tool is no longer pending review. Close to refresh the list.</Alert>}
        {!tool.source_enabled && <Alert severity="warning">Enable the MCP before approving this tool.</Alert>}
        {!!preview?.counts.blocked && <Alert severity="warning">{preview.blocked.map(item => item.reason).join('; ')}</Alert>}
        {error && <Alert severity="error" action={<Button color="inherit" size="small" disabled={busy} onClick={() => setAttempt(value => value + 1)}>Retry</Button>}>{error}</Alert>}
      </Stack>
    </DialogContent>
    <DialogActions sx={{ flexWrap: 'wrap', gap: 0.5, px: 2, pb: 2 }}>
      <Button color="inherit" disabled={busy} onClick={() => setDetails(value => !value)}>{details ? 'Hide details' : 'View details'}</Button>
      <Box sx={{ flex: 1 }} />
      <Button color="inherit" disabled={busy} onClick={close}>Ignore</Button>
      <Button variant="contained" disabled={busy || tool.status !== 'review' || !preview || !!preview.counts.blocked || !preview.counts.will_change}
        onClick={() => { void apply() }} startIcon={busy || loading ? <CircularProgress size={16} color="inherit" /> : undefined}>
        {updating && request.adopt_observed ? 'Approve update' : 'Approve'}
      </Button>
    </DialogActions>
  </Dialog>
}
