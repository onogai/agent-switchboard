import { tx } from './i18n'
import { Fragment, useRef, useState } from 'react'
import { useQueryClient } from '@tanstack/react-query'
import {
  Alert, Box, Button, Checkbox, Chip, CircularProgress, Dialog, DialogActions,
  DialogContent, DialogTitle, FormControlLabel, IconButton, Menu, MenuItem,
  Paper, Stack, Switch, Table, TableBody, TableCell, TableContainer, TableHead, TableRow,
  TextField, Tooltip, Typography,
} from '@mui/material'
import { KeyboardArrowDownRounded, KeyboardArrowRightRounded, RestartAltRounded, ViewColumnRounded, TimelineRounded, PushPinRounded, PushPinOutlined } from '@mui/icons-material'
import {
  adminApi, type BulkOperation, type BulkPreview, type BulkRequest,
  type GatewayProfile, type GatewaySource, type GatewayTool,
} from './adminApi'
import {
  createBulkPreviewGuard, groupGatewayTools, isGroupExpanded, isToolAvailable, grantLabel,
  toggleGroupExpanded, toggleSelectedIds, toolAccessCounts, visibleSelectionIds,
  type MatrixAccess, type MatrixFilters,
} from './gatewayMatrixModel'

type Props = {
  tools: GatewayTool[]
  sources: GatewaySource[]
  profiles: GatewayProfile[]
  savingToolId: string | null
  onChangeGrant: (tool: GatewayTool, profile: string, enabled: boolean) => Promise<void>
  onEdit: (tool: GatewayTool, profile?: string) => void
  onActivity?: (tool: GatewayTool) => void
  onBulkApplied: () => void
  initialAccess?: MatrixAccess
  initialSourceId?: string
}

const emptyFilters: MatrixFilters = { query: '', sourceId: 'all', profile: 'all', access: 'all' }

const actionNames: Record<BulkOperation, string> = {
  assign: 'Grant access',
  revoke: 'Revoke access',
  approve: 'Approve contracts',
  approve_assign: 'Approve and grant access',
}

export function GatewayToolMatrix({
  tools, sources, profiles, savingToolId, onChangeGrant, onEdit, onBulkApplied, onActivity,
  initialAccess = 'all', initialSourceId = 'all',
}: Props) {
  // Inside an MCP workspace, source identity is fixed by the parent card.
  // Reusing the matrix keeps per-tool editing, grants and atomic bulk preview.
  const scoped = initialSourceId !== 'all'
  const scopedSource = scoped ? sources.find(source => source.id === initialSourceId) : undefined
  const client = useQueryClient()
  const [presentationBusy, setPresentationBusy] = useState(false)
  const [filters, setFilters] = useState<MatrixFilters>(() => ({
    ...emptyFilters, access: initialAccess, sourceId: initialSourceId,
  }))
  // No group is expanded on first load. An explicit user action opens it.
  const [expanded, setExpanded] = useState<string[]>([])
  const [selectedIds, setSelectedIds] = useState<string[]>([])
  const [saveError, setSaveError] = useState('')
  const [bulkOperation, setBulkOperation] = useState<BulkOperation>('assign')
  const [bulkProfiles, setBulkProfiles] = useState<string[]>(['interactive'])
  const [shownProfiles, setShownProfiles] = useState<string[] | null>(null)
  const [columnMenuAnchor, setColumnMenuAnchor] = useState<HTMLElement | null>(null)
  const [adoptObserved, setAdoptObserved] = useState(false)
  const [bulkBusy, setBulkBusy] = useState(false)
  const [bulkPreview, setBulkPreview] = useState<BulkPreview | null>(null)
  const [bulkRequest, setBulkRequest] = useState<BulkRequest | null>(null)
  const [bulkNotice, setBulkNotice] = useState('')
  const previewGuard = useRef(createBulkPreviewGuard())

  const groups = groupGatewayTools(tools, sources, filters)
  const visibleIds = visibleSelectionIds(groups)
  const visibleSet = new Set(visibleIds)
  const selectedVisible = selectedIds.filter(id => visibleSet.has(id))
  const selectedSet = new Set(selectedVisible)
  const visibleCount = visibleIds.length
  const allVisibleSelected = visibleCount > 0 && selectedVisible.length === visibleCount
  const sourceIds = [...new Set([...sources.map(item => item.id), ...tools.map(item => item.source_id)])].sort()
  const counts = toolAccessCounts(tools)
  const columnProfiles = profiles.filter(profile => shownProfiles === null || shownProfiles.includes(profile.id))
  const colSpan = columnProfiles.length + 3
  const bulkNeedsProfiles = bulkOperation !== 'approve'
  const filtersChanged = Object.keys(emptyFilters).some(key =>
    filters[key as keyof MatrixFilters] !== (key === 'sourceId'
      ? initialSourceId : emptyFilters[key as keyof MatrixFilters]))

  const invalidatePreview = () => {
    previewGuard.current.invalidate()
    setBulkPreview(null)
    setBulkRequest(null)
  }
  const updateSelection = (ids: readonly string[], enabled: boolean) => {
    invalidatePreview()
    setSelectedIds(current => toggleSelectedIds(current, ids, enabled))
  }
  const clearSelection = () => {
    invalidatePreview()
    setSelectedIds([])
  }
  const setFilter = <K extends keyof MatrixFilters,>(key: K, value: MatrixFilters[K]) => {
    clearSelection()
    setExpanded([])
    setFilters(current => ({ ...current, [key]: value }))
  }
  const resetFilters = () => {
    clearSelection()
    setExpanded([])
    setFilters({ ...emptyFilters, sourceId: initialSourceId })
  }
  const toggleGroup = (id: string) => setExpanded(current => toggleGroupExpanded(current, id))
  const allExpanded = groups.length > 0 && groups.every(group => expanded.includes(group.id))
  const toggleBulkProfile = (profile: string, enabled: boolean) => {
    invalidatePreview()
    setBulkProfiles(current => enabled
      ? [...new Set([...current, profile])]
      : current.filter(value => value !== profile))
  }
  const previewBulk = async () => {
    // Only explicitly selected IDs, never all matching filters implicitly.
    const ids = [...selectedVisible].sort()
    if (!ids.length || ids.length > 2000 || bulkBusy || presentationBusy || savingToolId !== null ||
        (bulkNeedsProfiles && !bulkProfiles.length)) return
    const value: BulkRequest = {
      ids,
      operation: bulkOperation,
      profiles: bulkNeedsProfiles ? bulkProfiles : [],
      adopt_observed: (bulkOperation === 'approve' || bulkOperation === 'approve_assign') && adoptObserved,
    }
    setSaveError('')
    setBulkNotice('')
    const issued = previewGuard.current.begin()
    setBulkBusy(true)
    try {
      const preview = await adminApi.bulkPreview(value)
      if (!previewGuard.current.accepts(issued)) return
      setBulkRequest(value)
      setBulkPreview(preview)
    } catch (error) {
      if (previewGuard.current.accepts(issued)) {
        setSaveError(`Could not preview changes: ${error instanceof Error ? error.message : String(error)}`)
      }
    } finally {
      setBulkBusy(false)
    }
  }
  const applyBulk = async () => {
    if (!bulkRequest || !bulkPreview || bulkPreview.counts.blocked || bulkBusy ||
        bulkPreview.counts.requested !== selectedVisible.length) return
    setBulkBusy(true)
    setSaveError('')
    try {
      const result = await adminApi.bulkApply({ ...bulkRequest, snapshot: bulkPreview.snapshot, confirm: true })
      setBulkNotice(`Applied: ${result.counts.will_change} changed, ${result.counts.unchanged} unchanged.`)
      clearSelection()
      onBulkApplied()
    } catch (error) {
      setSaveError(`Changes were not applied: ${error instanceof Error ? error.message : String(error)}. Run the preview again.`)
      invalidatePreview()
      onBulkApplied()
    } finally {
      setBulkBusy(false)
    }
  }
  const changeGrant = async (tool: GatewayTool, profile: string, enabled: boolean) => {
    invalidatePreview()
    setSaveError('')
    try {
      await onChangeGrant(tool, profile, enabled)
    } catch (error) {
      setSaveError(`Could not change access for ${tool.public_name}: ${error instanceof Error ? error.message : String(error)}`)
    }
  }

  const changePresentation = async (action: () => Promise<void>) => {
    if (presentationBusy || bulkBusy || savingToolId !== null) return
    invalidatePreview()
    setSaveError('')
    setPresentationBusy(true)
    try {
      await action()
      onBulkApplied()
    } catch (error) {
      setSaveError(`Could not save presentation settings: ${error instanceof Error ? error.message : String(error)}`)
    } finally {
      setPresentationBusy(false)
    }
  }
  const toggleCatalog = (source: GatewaySource, checked: boolean) => changePresentation(async () => {
    const updated = await adminApi.setSource(source.id, { discovery_mode: checked ? 'catalog' : 'direct' })
    client.setQueryData<{ sources: GatewaySource[] }>(['gateway-sources'], current =>
      current ? { ...current, sources: current.sources.map(item => item.id === updated.id ? updated : item) } : current)
  })
  const togglePin = (tool: GatewayTool) => changePresentation(async () => {
    const updated = await adminApi.setTool(tool.id, { pinned: !tool.pinned })
    client.setQueryData<{ tools: GatewayTool[] }>(['gateway-tools'], current =>
      current ? { ...current, tools: current.tools.map(item => item.id === updated.id ? updated : item) } : current)
  })

  const quickFilters: { id: MatrixAccess; label: string; count: number }[] = [
    { id: 'all', label: 'All', count: tools.length },
    { id: 'review', label: 'Review', count: counts.review },
    { id: 'ungranted', label: 'No grants', count: counts.ungranted },
  ]

  return <Box sx={{ minWidth: 0, maxWidth: '100%' }}>
    {!scoped && <Stack direction="row" alignItems="baseline" gap={1} sx={{ mb: 1.5 }}>
      <Typography variant="h6" fontWeight={750}>Tools & access</Typography>
      <Typography variant="caption" color="text.secondary">
        {visibleCount} of {tools.length}
      </Typography>
    </Stack>}

    <Stack direction="row" alignItems="center" flexWrap="wrap" useFlexGap gap={1}
      sx={{ mb: 1, '& .MuiInputBase-root': { height: 36 } }}>
      <TextField label="Search tools" size="small" value={filters.query}
        onChange={event => setFilter('query', event.target.value)}
        sx={{ flex: { xs: '1 1 100%', sm: '2 1 225px' }, minWidth: 0 }} />
      {!scoped && <TextField select label="Upstream" size="small" value={filters.sourceId}
        onChange={event => setFilter('sourceId', event.target.value)}
        sx={{ flex: '1 1 175px' }}>
        <MenuItem value="all">All upstreams</MenuItem>
        {sourceIds.map(id => <MenuItem key={id} value={id}>{id}</MenuItem>)}
      </TextField>}
      <TextField select label="Profile" size="small" value={filters.profile}
        onChange={event => setFilter('profile', event.target.value)}
        sx={{ flex: { xs: '1 1 100%', sm: '0 1 175px' }, minWidth: { xs: 0, sm: 145 } }}>
        <MenuItem value="all">All profiles</MenuItem>
        {profiles.map(profile => <MenuItem key={profile.id} value={profile.id}>{profile.label}</MenuItem>)}
      </TextField>
      {scopedSource && <Tooltip title="Catalog mode: agents see catalog wrappers and pinned tools instead of all granted tools">
        <FormControlLabel sx={{ m: 0 }} label="Catalog"
          control={<Switch size="small" checked={scopedSource.discovery_mode === 'catalog'}
            disabled={presentationBusy || bulkBusy || savingToolId !== null}
            onChange={event => { void toggleCatalog(scopedSource, event.target.checked) }} />} />
      </Tooltip>}
      {!scoped && <Stack direction="row" alignItems="center" gap={0.5} flexWrap="wrap">
        {quickFilters.map(filter => <Chip key={filter.id} size="small"
          label={`${tx(filter.label)} · ${filter.count}`}
          color={filters.access === filter.id ? 'primary' : 'default'}
          variant={filters.access === filter.id ? 'filled' : 'outlined'}
          onClick={() => setFilter('access', filter.id)}
          sx={{ cursor: 'pointer' }} />)}
      </Stack>}
      {scoped && filters.access !== 'all' && <Chip size="small" variant="outlined"
        label={filters.access === 'review' ? 'Review' : 'No grants'}
        onDelete={() => setFilter('access', 'all')} />}
      <Tooltip title="Choose visible profile columns">
        <IconButton size="small" aria-label="Profile columns"
          onClick={event => setColumnMenuAnchor(event.currentTarget)}>
          <ViewColumnRounded fontSize="small" />
        </IconButton>
      </Tooltip>
      {filtersChanged && <Tooltip title="Reset tool filters">
        <IconButton size="small" aria-label="Reset tool filters" onClick={resetFilters}>
          <RestartAltRounded fontSize="small" />
        </IconButton>
      </Tooltip>}
      {!scoped && <Button size="small" disabled={!groups.length} onClick={() =>
        setExpanded(allExpanded ? [] : groups.map(group => group.id))}>
        {allExpanded ? 'Collapse all' : 'Expand all'}
      </Button>}
    </Stack>
    <Menu anchorEl={columnMenuAnchor} open={Boolean(columnMenuAnchor)}
      onClose={() => setColumnMenuAnchor(null)}>
      {profiles.map(profile => <MenuItem key={profile.id} onClick={() =>
        setShownProfiles(current => {
          const currentIds = current === null ? profiles.map(item => item.id) : current
          return currentIds.includes(profile.id)
            ? currentIds.filter(id => id !== profile.id)
            : [...new Set([...currentIds, profile.id])]
        })}>
        <Checkbox size="small"
          checked={shownProfiles === null || shownProfiles.includes(profile.id)} />
        {profile.label}
      </MenuItem>)}
    </Menu>

    {bulkNotice && <Alert severity="success" onClose={() => setBulkNotice('')} sx={{ mb: 1 }}>{bulkNotice}</Alert>}
    {saveError && <Alert severity="error" onClose={() => setSaveError('')} sx={{ mb: 1 }}>{saveError}</Alert>}

    {selectedVisible.length > 0 && <Paper variant="outlined" sx={{
      p: 1.5, mb: 1.5, borderColor: 'primary.main', bgcolor: 'action.hover',
    }}>
      <Stack direction={{ xs: 'column', lg: 'row' }} alignItems={{ lg: 'center' }} gap={1.5}>
        <Typography variant="subtitle2" sx={{ whiteSpace: 'nowrap', minWidth: 110 }}>
          {tx('Selected:')} {selectedVisible.length}
        </Typography>
        <TextField size="small" select label="Action" value={bulkOperation}
          disabled={bulkBusy || Boolean(bulkPreview)}
          onChange={event => {
            invalidatePreview()
            setBulkOperation(event.target.value as BulkOperation)
          }} sx={{ minWidth: { xs: 0, sm: 210 } }}>
          {(Object.keys(actionNames) as BulkOperation[]).map(operation =>
            <MenuItem key={operation} value={operation}>{tx(actionNames[operation])}</MenuItem>)}
        </TextField>
        {bulkNeedsProfiles && <Stack direction="row" flexWrap="wrap" gap={1}>
          {profiles.map(profile => <FormControlLabel key={profile.id}
            label={profile.label} sx={{ mr: 0.75 }}
            control={<Checkbox size="small" checked={bulkProfiles.includes(profile.id)}
              disabled={bulkBusy || Boolean(bulkPreview)}
              onChange={event => toggleBulkProfile(profile.id, event.target.checked)} />} />)}
        </Stack>}
        {(bulkOperation === 'approve' || bulkOperation === 'approve_assign') && <FormControlLabel
          label="Adopt upstream schemas" sx={{ mr: 0 }}
          control={<Checkbox size="small" checked={adoptObserved}
            disabled={bulkBusy || Boolean(bulkPreview)}
            onChange={event => { invalidatePreview(); setAdoptObserved(event.target.checked) }} />} />}
        <Box sx={{ flexGrow: 1 }} />
        <Button size="small" onClick={clearSelection} disabled={bulkBusy}>Clear</Button>
        <Button variant="contained" size="small" disabled={bulkBusy || presentationBusy || savingToolId !== null ||
          selectedVisible.length > 2000 || (bulkNeedsProfiles && bulkProfiles.length === 0)}
          onClick={() => { void previewBulk() }}>
          {bulkBusy ? 'Processing…' : `Preview · ${selectedVisible.length}`}
        </Button>
      </Stack>
      {selectedVisible.length > 50 && <Typography variant="caption" color="warning.main">
        Large selection: check the exact count and changes in the preview before applying.
      </Typography>}
    </Paper>}

    <Dialog open={bulkPreview !== null}
      onClose={() => { if (!bulkBusy) invalidatePreview() }} fullWidth maxWidth="sm">
      <DialogTitle>Confirm bulk operation</DialogTitle>
      <DialogContent>
        {bulkPreview && <Stack gap={1.5} sx={{ pt: 1 }}>
          <Typography><strong>{tx('Action:')}</strong> {tx(actionNames[bulkPreview.operation])}</Typography>
          <Typography><strong>{tx('Profiles:')}</strong> {bulkPreview.profiles.join(', ') || 'Unchanged'}</Typography>
          {bulkPreview.adopt_observed && <Alert severity="warning">
            Upstream schemas and annotations will replace the selected public contracts, including active tools.
            Local names, descriptions and existing grants will be preserved unless explicitly changed.
          </Alert>}
          <Typography><strong>{tx('Explicitly selected:')}</strong> {bulkPreview.counts.requested} {tx('tools')}</Typography>
          <Typography><strong>{tx('Will change:')}</strong> {bulkPreview.counts.will_change}</Typography>
          <Typography variant="body2">
            Contracts to approve: {bulkPreview.counts.will_approve};
            adopt: {bulkPreview.counts.will_adopt};
            grants to add: {bulkPreview.counts.will_assign};
            revoke: {bulkPreview.counts.will_revoke};
            unchanged: {bulkPreview.counts.unchanged}.
          </Typography>
          {bulkPreview.blocked.length > 0 && <Alert severity="error">
            Blocked: {bulkPreview.blocked.length} {tx('tools')}. {tx('The operation is atomic and will not apply partially.')}
            <Box component="ul" sx={{ pl: 2, mb: 0, maxHeight: 140, overflowY: 'auto' }}>
              {bulkPreview.blocked.map(item => <li key={item.id}>{item.id}: {item.reason}</li>)}
            </Box>
          </Alert>}
          <Box component="details">
            <Box component="summary" sx={{ cursor: 'pointer' }}>
              {tx('Review all')} {bulkPreview.changes.length} {tx('changes')}
            </Box>
            <Box sx={{ maxHeight: 230, overflowY: 'auto', mt: 1 }}>
              {bulkPreview.changes.map(change => <Typography key={change.id} variant="caption"
                sx={{ display: 'block', overflowWrap: 'anywhere' }}>
                {change.id}: {change.before.status} → {change.after.status};
                [{change.before.grants.join(', ')}] → [{change.after.grants.join(', ')}]
                {change.contract_fields?.length ? ` · ${tx('upstream replaces:')} ${change.contract_fields.join(', ')}` : ''}
              </Typography>)}
            </Box>
          </Box>
          <Typography variant="caption" color="text.secondary">
            The server rejects stale snapshots without partial changes.
          </Typography>
        </Stack>}
      </DialogContent>
      <DialogActions>
        <Button disabled={bulkBusy} onClick={invalidatePreview}>Cancel</Button>
        <Button variant="contained" color={bulkOperation === 'revoke' ? 'error' : 'primary'}
          disabled={bulkBusy || !bulkPreview || !bulkRequest ||
            bulkPreview.counts.blocked > 0 || bulkPreview.counts.will_change === 0 ||
            bulkPreview.counts.requested !== selectedVisible.length}
          onClick={() => { void applyBulk() }}>
          {bulkBusy ? 'Applying…' : 'Confirm and apply'}
        </Button>
      </DialogActions>
    </Dialog>

    <TableContainer component={Paper} variant="outlined"
      sx={{ width: '100%', maxWidth: '100%', minWidth: 0, overflowX: 'auto', maxHeight: { xs: 'none', sm: scoped ? 650 : 'max(360px, calc(100vh - 355px))' } }}>
      <Table size="small" stickyHeader aria-label="MCP tools and access profiles"
        sx={{ minWidth: 825,
          '& .MuiTableCell-root': { py: 0.6 },
        }}>
        <TableHead>
          <TableRow>
            <TableCell padding="checkbox" sx={{ width: 42 }}>
              <Checkbox size="small" aria-label="Select all filtered tools"
                checked={allVisibleSelected} indeterminate={selectedVisible.length > 0 && !allVisibleSelected}
                disabled={!visibleCount || bulkBusy}
                onChange={event => updateSelection(visibleIds, event.target.checked)} />
            </TableCell>
            <TableCell>Tool</TableCell>
            {columnProfiles.map(profile =>
              <TableCell key={profile.id} align="center" sx={{ width: 120 }}>{profile.label}</TableCell>)}
            <TableCell align="right" sx={{ width: 200 }}>Actions</TableCell>
          </TableRow>
        </TableHead>
        <TableBody>
          {groups.map(group => {
            const isCollapsed = !scoped && !isGroupExpanded(expanded, group.id)
            const groupIds = group.tools.map(tool => tool.id)
            const checkedCount = groupIds.filter(id => selectedSet.has(id)).length
            const availableCount = group.tools.filter(isToolAvailable).length
            const pendingCount = group.tools.filter(tool => tool.status === 'review').length
            return <Fragment key={group.id}>
              {!scoped && <TableRow sx={{ bgcolor: 'action.hover' }}>
                <TableCell colSpan={colSpan} sx={{ py: '3px !important', borderBottom: 1, borderColor: 'divider' }}>
                  <Stack direction="row" alignItems="center" gap={1} flexWrap="wrap">
                    <Checkbox size="small" checked={groupIds.length > 0 && checkedCount === groupIds.length}
                      indeterminate={checkedCount > 0 && checkedCount < groupIds.length}
                      disabled={bulkBusy} aria-label={`Select tools from ${group.id}`}
                      onChange={event => updateSelection(groupIds, event.target.checked)} />
                    <IconButton size="small"
                      aria-label={`${isCollapsed ? 'Expand' : 'Collapse'} ${group.id}`}
                      onClick={() => toggleGroup(group.id)}>
                      {isCollapsed ? <KeyboardArrowRightRounded fontSize="small" /> :
                        <KeyboardArrowDownRounded fontSize="small" />}
                    </IconButton>
                    <Typography fontWeight={750} variant="body2">{group.id}</Typography>
                    <Chip size="small" variant="outlined" label={tx(group.enabled ? group.status : 'disabled')}
                      color={!group.enabled || group.status === 'offline' ? 'error' :
                        group.status === 'online' ? 'success' : 'default'} />
                    <Typography variant="caption" color="text.secondary">
                      {group.tools.length} {tx('tools')} · {availableCount} {tx('available')}
                    </Typography>
                    {pendingCount > 0 && <Chip size="small" variant="outlined" color="warning"
                      label={`${pendingCount} ${tx('review')}`} />}
                  </Stack>
                </TableCell>
              </TableRow>}
              {!isCollapsed && group.tools.map(tool => {
                const pending = savingToolId === tool.id
                return <TableRow key={tool.id} hover selected={selectedSet.has(tool.id)}>
                  <TableCell padding="checkbox">
                    <Checkbox size="small" checked={selectedSet.has(tool.id)} disabled={bulkBusy}
                      inputProps={{ 'aria-label': `Select ${tool.public_name}` }}
                      onChange={event => updateSelection([tool.id], event.target.checked)} />
                  </TableCell>
                  <TableCell sx={{ maxWidth: 420 }}>
                    <Stack direction="row" alignItems="center" gap={0.75} sx={{ minWidth: 0 }}>
                      <Tooltip title={tool.pinned ? 'Unpin tool' : 'Pin tool for direct visibility in Catalog mode'}>
                        <span><IconButton size="small" sx={{ p: 0.25 }}
                          color={tool.pinned ? 'primary' : 'default'}
                          aria-label={`${tool.pinned ? 'Unpin' : 'Pin'} ${tool.public_name}`}
                          aria-pressed={Boolean(tool.pinned)}
                          disabled={presentationBusy || bulkBusy || savingToolId !== null}
                          onClick={() => { void togglePin(tool) }}>
                          {tool.pinned ? <PushPinRounded fontSize="small" /> : <PushPinOutlined fontSize="small" />}
                        </IconButton></span>
                      </Tooltip>
                      <Typography variant="body2" fontWeight={600} noWrap sx={{ minWidth: 0, flexShrink: 0, maxWidth: '68%' }}>
                        {tool.public_name}
                      </Typography>
                      <Tooltip title={tool.description || 'No description'}>
                        <Typography variant="caption" color="text.secondary" noWrap sx={{ minWidth: 0 }}>
                          {tool.parent_id ? 'Variant · ' : ''}{tool.description}
                        </Typography>
                      </Tooltip>
                      {tool.status === 'missing' && <Chip size="small" label="Missing" color="warning" variant="outlined" />}
                      {pending && <CircularProgress size={14} aria-label="Saving access" />}
                    </Stack>
                  </TableCell>
                  {columnProfiles.map(profile => (
                    <TableCell key={profile.id} align="center" sx={{ px: 0.5 }}>
                      <Button size="small" variant="outlined"
                        color={tool.executable_profiles.includes(profile.id) ? 'success' : tool.grants.includes(profile.id) ? 'warning' : 'inherit'}
                        disabled={savingToolId !== null || presentationBusy}
                        onClick={() => { void changeGrant(tool, profile.id, !tool.grants.includes(profile.id)) }}
                        aria-label={tool.public_name + ': ' + profile.label}>
                        {tx(grantLabel(tool, profile.id))}
                      </Button>
                      {tool.status === 'review' && <Button size="small" color="warning"
                        onClick={() => onEdit(tool, profile.id)} aria-label={tool.public_name + ': ' + profile.label + ' requires review'}>Review</Button>}
                    </TableCell>
                  ))}
                  <TableCell align="right">
                    <Stack direction="row" justifyContent="flex-end" alignItems="center" gap={0.75}>
                      {onActivity && <Tooltip title="Activity">
                        <IconButton size="small" aria-label={tx('Activity') + ': ' + tool.public_name} onClick={() => onActivity(tool)}>
                          <TimelineRounded fontSize="small" />
                        </IconButton>
                      </Tooltip>}
                      <Button size="small" onClick={() => onEdit(tool)} sx={{ minWidth: 0, px: 0.75 }}>
                        {tool.status === 'review' ? 'Review' : 'Details'}
                      </Button>
                    </Stack>
                  </TableCell>
                </TableRow>
              })}
            </Fragment>
          })}
          {groups.length === 0 && <TableRow>
            <TableCell colSpan={colSpan} align="center" sx={{ py: 4 }}>
              <Typography variant="body2" color="text.secondary">
                {tools.length ? 'No tools match these filters.' : 'No tools discovered yet.'}
              </Typography>
            </TableCell>
          </TableRow>}
        </TableBody>
      </Table>
    </TableContainer>
    {!scoped && <Typography variant="caption" color="text.secondary" sx={{ display: 'block', mt: 1 }}>
      Grants and approved contracts control access. Last-seen health is diagnostic; a failed check does not block another call.
      Checkbox changes are saved immediately.
    </Typography>}
  </Box>
}
