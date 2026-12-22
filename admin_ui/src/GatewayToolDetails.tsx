import { tx } from './i18n'
import { useState } from 'react'
import {
  Accordion, AccordionDetails, AccordionSummary, Alert, Box, Button,
  Chip, CircularProgress,
  Divider, Drawer, IconButton, Stack, Tab, Tabs, TextField,
  Typography,
} from '@mui/material'
import { CloseRounded, ExpandMoreRounded } from '@mui/icons-material'
import {
  adminApi, type GatewayProfile, type GatewayTool,
} from './adminApi'
import { isToolAvailable, grantLabel } from './gatewayMatrixModel'
import {
  contractChanges, contractDifferences, metadataChanges,
  observedContract, toolContractDraft, toolMetadataDraft,
} from './toolDetailsModel'

type Section = 'overview' | 'access' | 'contract' | 'settings'
type Props = {
  tool: GatewayTool
  profiles: GatewayProfile[]
  onClose: () => void
  onUpdated: (tool: GatewayTool, notice: string) => void
  onChangeGrant: (tool: GatewayTool, profile: string, enabled: boolean) => Promise<void>
  onReview: (profile?: string) => void
  onCreateVariant: (tool: GatewayTool) => void
}

const jsonText = (value: unknown) => JSON.stringify(value, null, 2)
const contractLabels = {
  input_schema: 'Request parameters (inputSchema)',
  output_schema: 'Response format (outputSchema)',
  annotations: 'MCP annotations',
  meta: 'MCP meta',
} as const

function PreviewField({ label, value }: { label: string; value: unknown }) {
  return <Accordion disableGutters variant="outlined" sx={{ boxShadow: 'none', mb: 1 }}>
    <AccordionSummary expandIcon={<ExpandMoreRounded />}>
      <Typography fontWeight={600} variant="body2">{label}</Typography>
    </AccordionSummary>
    <AccordionDetails sx={{ pt: 0 }}>
      <Box component="pre" sx={{
        whiteSpace: 'pre-wrap', overflowWrap: 'anywhere', bgcolor: 'action.hover',
        p: 1.5, borderRadius: 1, fontSize: 12, maxHeight: 240, overflow: 'auto', m: 0,
      }}>{jsonText(value)}</Box>
    </AccordionDetails>
  </Accordion>
}

export function GatewayToolDetails({ tool, profiles, onClose, onUpdated, onChangeGrant, onReview, onCreateVariant }: Props) {
  const [section, setSection] = useState<Section>(tool.status === 'review' ? 'contract' : 'overview')
  const [metadata, setMetadata] = useState(() => toolMetadataDraft(tool))
  const [contract, setContract] = useState(() => toolContractDraft(tool))
  const [override, setOverride] = useState<string | null>(tool.description_override ?? null)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const metadataDirty = Object.keys(metadataChanges(tool, metadata)).length > 0
  const contractDirty = JSON.stringify(contract) !== JSON.stringify(toolContractDraft(tool))
  const overrideDirty = override !== (tool.description_override ?? null)
  const dirty = metadataDirty || contractDirty || overrideDirty
  const online = tool.source_enabled && tool.source_status === 'online'
  const available = isToolAvailable(tool)
  const diffs = contractDifferences(tool)
  const observed = observedContract(tool)

  const resetDrafts = () => {
    setMetadata(toolMetadataDraft(tool))
    setContract(toolContractDraft(tool))
    setOverride(tool.description_override ?? null)
  }

  const leaveDraft = () => {
    if (dirty && !window.confirm('You have unsaved changes. Discard them?')) return false
    resetDrafts()
    setError('')
    return true
  }

  const close = () => {
    if (busy || !leaveDraft()) return
    onClose()
  }
  const navigate = (next: Section) => {
    if (busy || next === section || !leaveDraft()) return
    setNotice('')
    setSection(next)
  }
  const save = async (changes: Record<string, unknown>, message: string) => {
    if (!Object.keys(changes).length || busy) return
    setBusy(true); setError(''); setNotice('')
    try {
      const updated = await adminApi.setTool(tool.id, changes)
      setMetadata(toolMetadataDraft(updated))
      setContract(toolContractDraft(updated))
      setOverride(updated.description_override ?? null)
      setNotice(message)
      onUpdated(updated, message)
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    } finally { setBusy(false) }
  }

  const saveMetadata = async () => {
    const changes = metadataChanges(tool, metadata)
    if (overrideDirty) changes.description_override = override
    if (!Object.keys(changes).length) return
    await save(changes, 'Public names and descriptions updated.')
  }
  const saveContract = async () => {
    try {
      const changes = contractChanges(tool, contract)
      if (!Object.keys(changes).length) {
        setContract(toolContractDraft(tool))
        return
      }
      if (!window.confirm('Change the public contract? Incompatible schemas can block tool execution.')) return
      await save(changes, 'Public schema saved without changing review status or grants.')
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    }
  }
  const saveGrant = async (profile: string, enabled: boolean) => {
    setBusy(true); setError(''); setNotice('')
    try {
      await onChangeGrant(tool, profile, enabled)
      setNotice('Access grants saved.')
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    } finally { setBusy(false) }
  }

  const review = (profile?: string) => {
    if (!busy && leaveDraft()) onReview(profile)
  }

  return <>
    <Drawer anchor="right" open onClose={close} PaperProps={{
      sx: { width: { xs: '100%', md: 760 }, maxWidth: '100vw', display: 'flex' },
    }}>
      <Box sx={{ px: { xs: 2, md: 3 }, pt: 2, pb: 1.5, borderBottom: 1, borderColor: 'divider' }}>
        <Stack direction="row" gap={1.5} alignItems="flex-start">
          <Box sx={{ flex: 1, minWidth: 0 }}>
            <Typography variant="h6" fontWeight={750} sx={{ overflowWrap: 'anywhere' }}>
              {tool.public_name}
            </Typography>
            <Stack direction="row" gap={1} alignItems="center" flexWrap="wrap" sx={{ mt: 0.75 }}>
              <Chip size="small" label={tx(tool.status)} variant="outlined"
                color={tool.status === 'review' ? 'warning' : tool.status === 'active' ? 'success' : 'error'} />
              <Chip size="small" label={tool.source_enabled ? tx(tool.source_status) : tx('MCP disabled')}
                variant="outlined" color={online ? 'success' : 'default'} />
              <Typography variant="caption" color="text.secondary">{tool.source_id}</Typography>
            </Stack>
          </Box>
          <IconButton onClick={close} disabled={busy} aria-label="Close details">
            <CloseRounded />
          </IconButton>
        </Stack>
        <Tabs value={section} onChange={(_, value: Section) => navigate(value)} variant="scrollable"
          scrollButtons="auto" aria-label="Tool actions"
          sx={{ mt: 1.5, minHeight: 40, '& .MuiTab-root': { minHeight: 40, py: 0, px: 1.5, fontSize: 13 } }}>
          <Tab value="overview" label="Overview" />
          <Tab value="access" label="Access" />
          <Tab value="contract" label={tool.status === 'review' ? 'Contract · review' : 'Contract'} />
          <Tab value="settings" label="Name & description" />
        </Tabs>
      </Box>
      <Box sx={{ flex: 1, minHeight: 0, overflowY: 'auto', px: { xs: 2, md: 3 }, py: 2.5 }}>
        {error && <Alert severity="error" sx={{ mb: 2 }} onClose={() => setError('')}>{error}</Alert>}
        {notice && <Alert severity="success" sx={{ mb: 2 }} onClose={() => setNotice('')}>{notice}</Alert>}
        {section === 'overview' && <Stack spacing={2.5}>
          <Box>
            <Typography variant="subtitle1" fontWeight={750}>
              {tool.title || tool.public_name}
            </Typography>
            <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap', mt: 0.75 }}>
              {(tool.description_override ?? tool.description) || 'No description provided.'}
            </Typography>
          </Box>
          <Alert severity={available && tool.grants.length ? 'success' : 'warning'}>
            {tool.status === 'missing' ? `Missing from upstream discovery. Stored approval: ${tool.approval_status}. Grants are retained, but execution is blocked.` :
              !tool.source_enabled ? 'The upstream is disabled; its tools cannot run.' :
              tool.status === 'review' ? 'The contract needs review. Saved grants do not enable execution yet.' :
              !tool.grants.length ? 'The contract is active, but no profiles have been granted access.' :
              !available ? 'Stored grants exist, but execution is blocked.' :
              tool.source_status !== 'online'
                ? 'Last health check failed. The approved tool can still attempt a live call.'
                : 'The contract is active. The tool is eligible in the enabled profiles shown below.'}
          </Alert>
          <Stack alignItems="flex-start" gap={0.5}>
          <Button size="small" variant="outlined" disabled={busy || dirty}
            onClick={() => { void save({ pinned: !tool.pinned }, 'Catalog pin updated.') }}>
            {tool.pinned ? 'Unpin tool' : 'Pin tool'}
          </Button>
          <Typography variant="caption" color="text.secondary">Pins keep granted tools directly visible in Catalog mode.</Typography>
          </Stack>
          <Box>
            <Typography variant="subtitle2" fontWeight={700} sx={{ mb: 1 }}>Access grants</Typography>
            <Stack direction="row" flexWrap="wrap" gap={1}>
              {profiles.map(profile => <Chip key={profile.id} size="small" variant="outlined"
                color={tool.grants.includes(profile.id) ? 'primary' : 'default'}
                label={profile.label + ': ' + tx(grantLabel(tool, profile.id))} />)}
            </Stack>
            <Button size="small" sx={{ mt: 1 }} onClick={() => navigate('access')}>Manage access</Button>
          </Box>
          {tool.effects && <Box>
            <Typography variant="subtitle2" fontWeight={700}>Side effects</Typography>
            <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap', mt: 0.5 }}>{tool.effective_effects ?? tool.effects}</Typography>
          </Box>}
          <Divider />
          <Stack spacing={0.75}>
            <Typography variant="caption" color="text.secondary">Registry ID: {tool.id}</Typography>
            <Typography variant="caption" color="text.secondary">Upstream name: {tool.upstream_name}</Typography>
            {tool.parent_id && <Typography variant="caption" color="text.secondary">Parent tool: {tool.parent_id}</Typography>}
            {tool.aliases.length > 0 && <Typography variant="caption" color="text.secondary">
              Aliases: {tool.aliases.join(', ')}
            </Typography>}
          </Stack>
          {tool.status === 'review' && <Button variant="contained" onClick={() => review()}>
            Review contract
          </Button>}
          {!tool.parent_id && tool.status !== 'missing' && <Button variant="outlined" onClick={() => onCreateVariant(tool)}>
            Create restricted variant…
          </Button>}
        </Stack>}

        {section === 'access' && <Stack spacing={2.5}>
          <Box>
            <Typography variant="subtitle1" fontWeight={750}>Who can call this tool?</Typography>
            <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
              Each change is saved immediately and only updates grants. Name, description and contract remain unchanged.
            </Typography>
          </Box>
          {profiles.map(profile => <Box key={profile.id}
            sx={{ border: 1, borderColor: 'divider', borderRadius: 2, px: 2, py: 1.5 }}>
            <Stack direction="row" justifyContent="space-between" alignItems="center" gap={1}>
              <Typography fontWeight={650}>{profile.label}</Typography>
              <Stack direction="row" gap={1}>
                {tool.status === 'review' && <Button size="small" color="warning" variant="outlined"
                  onClick={() => review(profile.id)}>Review</Button>}
                <Button size="small" variant="outlined"
                  color={tool.executable_profiles.includes(profile.id) ? 'success' : tool.grants.includes(profile.id) ? 'warning' : 'inherit'} disabled={busy}
                  onClick={() => { void saveGrant(profile.id, !tool.grants.includes(profile.id)) }}>
                  {tx(grantLabel(tool, profile.id))}
                </Button>
              </Stack>
            </Stack>
          </Box>)}
          {!available && <Alert severity="warning">
            Grants can be saved even when execution is blocked. Eligibility depends on approval, presence, source and profile settings; cached health is diagnostic.
          </Alert>}
          <Typography variant="caption" color="text.secondary">
            For bulk access changes, select multiple tools in the main table.
          </Typography>
        </Stack>}

        {section === 'contract' && <Stack spacing={2.25}>
          <Box>
            <Typography variant="subtitle1" fontWeight={750}>Public contract and upstream discovery</Typography>
            <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
              The Gateway contract defines what an agent sees. Discovery shows what the upstream currently advertises.
              This comparison is informational; the server validates compatibility and approval.
            </Typography>
          </Box>
          <Stack direction="row" gap={1} flexWrap="wrap">
            {(['input_schema', 'output_schema', 'annotations'] as const).map(field =>
              <Chip key={field} size="small" variant="outlined"
                label={`${field} · ${tx(diffs.includes(field) ? 'differs' : 'matches')}`}
                color={diffs.includes(field) ? 'warning' : 'success'} />)}
          </Stack>
          {tool.status === 'review' && <Button variant="contained" disabled={busy || dirty}
            onClick={() => review()}>Review contract</Button>}
          <Divider />
          <Typography variant="subtitle2" fontWeight={750}>Public schemas</Typography>
          <PreviewField label={contractLabels.input_schema} value={tool.input_schema} />
          <PreviewField label={contractLabels.output_schema} value={tool.output_schema} />
          <PreviewField label={contractLabels.annotations} value={tool.annotations} />
          <Typography variant="subtitle2" fontWeight={750}>Current upstream</Typography>
          <PreviewField label="inputSchema upstream" value={observed.input_schema} />
          <PreviewField label="outputSchema upstream" value={observed.output_schema} />
          <PreviewField label="annotations upstream" value={observed.annotations} />
          <PreviewField label={contractLabels.meta} value={tool.meta} />
          <Divider />
          <Accordion disableGutters variant="outlined">
            <AccordionSummary expandIcon={<ExpandMoreRounded />}>
              <Box>
                <Typography fontWeight={700} variant="body2">Advanced JSON editing</Typography>
                <Typography variant="caption" color="text.secondary">
                  Only for manually editing public schemas. Does not approve the contract or change grants.
                </Typography>
              </Box>
            </AccordionSummary>
            <AccordionDetails>
              <Stack spacing={2}>
                {(['input_schema', 'output_schema', 'annotations', 'meta'] as const).map(field =>
                  <TextField key={field} label={contractLabels[field]} size="small" multiline minRows={3}
                    maxRows={12} value={contract[field]} disabled={busy}
                    onChange={event => { setError(''); setContract(current => ({
                      ...current, [field]: event.target.value,
                    })) }}
                    InputProps={{ sx: { fontFamily: 'monospace', fontSize: 12 } }} />)}
                <Typography variant="caption" color="text.secondary">
                  Enter a JSON object (or null, except for inputSchema). Only edited fields will be updated.
                </Typography>
                <Stack direction="row" justifyContent="flex-end" gap={1}>
                  <Button size="small" disabled={busy || !contractDirty}
                    onClick={() => { setContract(toolContractDraft(tool)); setError('') }}>Reset</Button>
                  <Button size="small" variant="contained" disabled={busy || !contractDirty}
                    onClick={() => { void saveContract() }}>Save JSON contract</Button>
                </Stack>
              </Stack>
            </AccordionDetails>
          </Accordion>
        </Stack>}

        {section === 'settings' && <Stack spacing={2}>
          <Box>
            <Typography variant="subtitle1" fontWeight={750}>How agents see this tool</Typography>
            <Typography variant="body2" color="text.secondary" sx={{ mt: 0.5 }}>
              Editing names, descriptions or aliases does not approve the contract or change grants.
            </Typography>
          </Box>
          <TextField size="small" label="Public name" value={metadata.public_name} disabled={busy}
            onChange={event => setMetadata(current => ({ ...current, public_name: event.target.value }))} />
          {metadata.public_name !== tool.public_name && <Alert severity="warning">
            Renaming changes the MCP tool name shown to agents. Existing references may break.
          </Alert>}
          <TextField size="small" label="UI title" value={metadata.title} disabled={busy}
            onChange={event => setMetadata(current => ({ ...current, title: event.target.value }))} />
          <TextField size="small" label="Base public description" multiline minRows={3} value={metadata.description}
            disabled={busy} onChange={event => setMetadata(current => ({
              ...current, description: event.target.value,
            }))} />
          <TextField size="small" label="Description override" multiline minRows={3}
            value={override ?? ''} disabled={busy}
            onChange={event => setOverride(event.target.value)}
            inputProps={{ maxLength: 20000 }}
            helperText={override === null ? 'Using base public description' : 'Local override, preserved on refresh'} />
          <Button size="small" disabled={busy || override === null} onClick={() => setOverride(null)}>
            Use base description
          </Button>
          {typeof tool.observed?.description === 'string' &&
            <Box component="details"><summary>Original upstream description</summary>
              <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{tool.observed.description}</Typography>
            </Box>}

          <TextField size="small" label="Side effects" multiline minRows={2} value={metadata.effects}
            disabled={busy} onChange={event => setMetadata(current => ({
              ...current, effects: event.target.value,
            }))} />
          <TextField size="small" label="Aliases (comma-separated)" value={metadata.aliases} disabled={busy}
            onChange={event => setMetadata(current => ({ ...current, aliases: event.target.value }))} />
          <Stack direction="row" justifyContent="flex-end" gap={1}>
            <Button disabled={busy || (!metadataDirty && !overrideDirty)}
              onClick={() => { setMetadata(toolMetadataDraft(tool)); setOverride(tool.description_override ?? null); setError('') }}>Reset</Button>
            <Button variant="contained" disabled={busy || (!metadataDirty && !overrideDirty) || !metadata.public_name.trim()}
              onClick={() => { void saveMetadata() }}>Save name & description</Button>
          </Stack>
        </Stack>}
      </Box>
      <Box sx={{ p: 1.5, borderTop: 1, borderColor: 'divider', display: 'flex',
        alignItems: 'center', justifyContent: 'space-between', gap: 1 }}>
        <Typography variant="caption" color={dirty ? 'warning.main' : 'text.secondary'}>
          {busy ? <><CircularProgress size={12} sx={{ mr: 1 }} />Saving…</> :
            dirty ? 'Unsaved changes' : 'Gateway Registry data'}
        </Typography>
        <Button onClick={close} disabled={busy}>Close</Button>
      </Box>
    </Drawer>
  </>
}
