import { useEffect, useRef, useState } from 'react'
import { useSearchParams } from 'react-router'
import { useMutation, useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Box, Button, Dialog, DialogActions, DialogContent, DialogTitle, Drawer, FormControlLabel, Switch, Menu, MenuItem, Paper, Stack, Typography } from '@mui/material'
import { AddRounded, ExpandMoreRounded, HistoryRounded, SettingsOutlined, ShieldOutlined } from '@mui/icons-material'
import { tx } from './i18n'
import { adminApi, type AuditEvent, type GatewaySource, type GatewayTool } from './adminApi'
import { GatewayToolMatrix } from './GatewayToolMatrix'
import { ActivityDialog, type ActivityScope } from './GatewayActivity'
import { GatewayToolDetails } from './GatewayToolDetails'
import { GatewayQuickApproval } from './GatewayQuickApproval'
import { GatewaySourcesPanel } from './GatewaySourcesPanel'
import { GatewayProfilesPanel } from './GatewayProfilesPanel'
import { type MatrixAccess } from './gatewayMatrixModel'
import type { UpstreamFilter } from './upstreamPanelModel'
import { consumeToolLink } from './toolDetailsModel'
import { ErrorNotice, Loading } from './AdminNotices'
import { GatewaySourceDialog } from './GatewaySourceDialog'
import { GatewayVariantDialog } from './GatewayVariantDialog'
import { managerPageSx } from './adminLayout'

function pretty(value: unknown) { return JSON.stringify(value, null, 2) }

function auditValue(value: string | null) {
  if (!value) return '—'
  try { return pretty(JSON.parse(value)) } catch { return value }
}

/** Bulk audit events use target="tools", with actual IDs in changes[]. */
function auditBelongsToSource(event: AuditEvent, sourceId: string | null): boolean {
  if (!sourceId) return true
  if (event.target === sourceId || event.target.startsWith(sourceId + '/')) return true
  if (event.action !== 'tools_bulk' || !event.after_json) return false
  try {
    const payload: unknown = JSON.parse(event.after_json)
    if (!payload || typeof payload !== 'object' || !('changes' in payload)) return false
    const changes = (payload as { changes?: unknown }).changes
    return Array.isArray(changes) && changes.some(change =>
      change && typeof change === 'object' && 'id' in change &&
      typeof change.id === 'string' && change.id.startsWith(sourceId + '/'))
  } catch {
    return false
  }
}

export function GatewayPage() {
  const client = useQueryClient()
  const [params, setParams] = useSearchParams()
  // Accept legacy links into the old Tools/Upstream tabs, while new links
  // target one expanded MCP directly (?mcp=id&tool=id).
  const filterParam = params.get('filter') || params.get('access')
  const initialFilter: UpstreamFilter = filterParam && [
    'attention', 'review', 'ungranted', 'online', 'disabled',
  ].includes(filterParam) ? filterParam as UpstreamFilter : 'all'
  const initialAccess: MatrixAccess = initialFilter === 'review' ? 'review' :
    initialFilter === 'ungranted' ? 'ungranted' : 'all'
  const [manageAnchor, setManageAnchor] = useState<HTMLElement | null>(null)
  const [settingsOpen, setSettingsOpen] = useState(false)
  const settings = useQuery({ queryKey: ['gateway-settings'], queryFn: adminApi.gatewaySettings, enabled: settingsOpen })
  const saveSettings = useMutation({
    mutationFn: adminApi.setGatewaySettings,
    onSuccess: value => client.setQueryData(['gateway-settings'], value),
  })
  const [profilesOpen, setProfilesOpen] = useState(params.get('section') === 'profiles')
  const [historyOpen, setHistoryOpen] = useState(params.get('section') === 'audit')
  const [activityScope, setActivityScope] = useState<ActivityScope | null>(null)
  const [historySource, setHistorySource] = useState<string | null>(null)
  const profiles = useQuery({ queryKey: ['gateway-profiles'], queryFn: adminApi.profiles })
  const sources = useQuery({ queryKey: ['gateway-sources'], queryFn: adminApi.sources })
  const tools = useQuery({ queryKey: ['gateway-tools'], queryFn: adminApi.tools })
  const audit = useQuery({ queryKey: ['gateway-audit'], queryFn: adminApi.audit, enabled: historyOpen })
  const linkedToolId = params.get('tool')
  const linkedTool = linkedToolId ? tools.data?.tools.find(value =>
    value.id === linkedToolId || value.public_name === linkedToolId) : null
  const previousSource = params.get('source')
  const expandedId = params.get('mcp') ||
    (previousSource && previousSource !== 'all' ? previousSource : null) ||
    linkedTool?.source_id || null
  const selectMcp = (id: string | null) => {
    setParams(current => {
      const next = new URLSearchParams(current)
      next.delete('section'); next.delete('source'); next.delete('tool')
      if (id) next.set('mcp', id)
      else next.delete('mcp')
      return next
    })
  }
  const [source, setSource] = useState<GatewaySource | 'new' | null>(null)
  const [toolId, setToolId] = useState<string | null>(null)
  const tool = tools.data?.tools.find(value => value.id === toolId) ?? null
  const handledToolLink = useRef<string | null>(null)
  const [reviewProfile, setReviewProfile] = useState<string | null>(null)
  const [advancedTool, setAdvancedTool] = useState(false)
  const [variant, setVariant] = useState<GatewayTool | null>(null)
  const [notice, setNotice] = useState('')
  const [savingGrantId, setSavingGrantId] = useState<string | null>(null)
  useEffect(() => {
    const link = consumeToolLink(handledToolLink.current, linkedToolId, Boolean(linkedTool))
    handledToolLink.current = link.handled
    if (link.open && linkedTool) {
      setToolId(linkedTool.id); setReviewProfile(null); setAdvancedTool(false)
    }
  }, [linkedToolId, linkedTool])
  const closeTool = () => {
    // The router may still expose the old URL while local state and query
    // invalidation render. Treat that link as already consumed.
    handledToolLink.current = linkedToolId
    setToolId(null); setReviewProfile(null); setAdvancedTool(false)
    if (params.get('tool')) {
      setParams(current => {
        const next = new URLSearchParams(current)
        next.delete('tool')
        return next
      }, { replace: true })
    }
  }
  const openHistory = (sourceId: string | null = null) => {
    setHistorySource(sourceId)
    setHistoryOpen(true)
  }
  const refreshData = () => {
    client.invalidateQueries({ queryKey: ['gateway-sources'] })
    client.invalidateQueries({ queryKey: ['gateway-profiles'] })
    client.invalidateQueries({ queryKey: ['gateway-tools'] })
    client.invalidateQueries({ queryKey: ['gateway-audit'] })
  }
  const toggleSource = async (value: GatewaySource, enabled: boolean) => {
    const updated = await adminApi.setSource(value.id, { enabled })
    client.setQueryData<{ sources: GatewaySource[] }>(['gateway-sources'], current =>
      current ? { ...current, sources: current.sources.map(item => item.id === updated.id ? updated : item) } : current)
    setNotice(`MCP ${value.id} ${enabled ? 'enabled' : 'disabled'}. Discovery requested.`)
    refreshData()
  }
  const openSource = (value: GatewaySource | 'new') => setSource(value)
  const deleteSource = async (value: GatewaySource) => {
    const result = await adminApi.deleteSource(value.id, value.revision)
    setNotice(`MCP ${value.label} removed from Gateway (${result.tools_removed} tools, ${result.grants_removed} grants).`)
    refreshData()
  }
  const openTool = (value: GatewayTool, profile: string | null = null) => {
    handledToolLink.current = value.id
    setToolId(value.id); setReviewProfile(profile); setAdvancedTool(false)
    // Keep a shareable deep link while the details dialog is open.
    setParams(current => {
      const next = new URLSearchParams(current)
      next.delete('section'); next.delete('source')
      next.set('mcp', value.source_id)
      next.set('tool', value.id)
      return next
    }, { replace: true })
  }
  const toolUpdated = (updated: GatewayTool, message: string) => {
    setNotice(message)
    client.setQueryData<{ tools: GatewayTool[] }>(['gateway-tools'], current =>
      current ? { ...current, tools: current.tools.map(item => item.id === updated.id ? updated : item) } : current)
    refreshData()
  }
  const toolApproved = () => {
    closeTool()
    setNotice(tx('Tool approved.'))
    refreshData()
  }
  const saveGrant = async (value: GatewayTool, profile: string, enabled: boolean): Promise<void> => {
    setSavingGrantId(value.id)
    try {
      await adminApi.setGrant(value.id, profile, enabled)
      await Promise.all([
        client.invalidateQueries({ queryKey: ['gateway-tools'] }),
        client.invalidateQueries({ queryKey: ['gateway-sources'] }),
        client.invalidateQueries({ queryKey: ['gateway-audit'] }),
      ])
    } finally {
      setSavingGrantId(null)
    }
  }
  const refreshSourceTools = async (value: GatewaySource) => {
    const updated = await adminApi.refreshSourceTools(value.id)
    setNotice(`Refreshed tool catalog for ${updated.label}. Status: ${updated.status}`)
    refreshData()
  }

  const historyEvents = (audit.data?.events || []).filter((event: AuditEvent) =>
    auditBelongsToSource(event, historySource))
  const gatewayActions = <Stack direction="row" useFlexGap gap={0.75} flexWrap="wrap">
    <Button size="small" variant="outlined" endIcon={<ExpandMoreRounded />}
      aria-haspopup="menu" aria-expanded={Boolean(manageAnchor)}
      onClick={event => setManageAnchor(event.currentTarget)}>{tx('Manage')}</Button>
    <Menu anchorEl={manageAnchor} open={Boolean(manageAnchor)} onClose={() => setManageAnchor(null)}>
      <MenuItem onClick={() => { setManageAnchor(null); setProfilesOpen(true) }}>
        <ShieldOutlined fontSize="small" color="action" sx={{ mr: 1.5 }} />
        <Box><Typography variant="body2" fontWeight={600}>{tx('Access profiles')}</Typography>
          <Typography variant="caption" color="text.secondary">{tx('Manage agent access profiles')}</Typography></Box>
      </MenuItem>
      <MenuItem onClick={() => { setManageAnchor(null); saveSettings.reset(); setSettingsOpen(true) }}>
        <SettingsOutlined fontSize="small" color="action" sx={{ mr: 1.5 }} />
        <Typography variant="body2" fontWeight={600}>{tx('Settings')}</Typography>
      </MenuItem>
      <MenuItem onClick={() => { setManageAnchor(null); openHistory() }}>
        <HistoryRounded fontSize="small" color="action" sx={{ mr: 1.5 }} />
        <Box><Typography variant="body2" fontWeight={600}>{tx('Change history')}</Typography>
          <Typography variant="caption" color="text.secondary">{tx('Review configuration changes')}</Typography></Box>
      </MenuItem>
    </Menu>
    <Button size="small" variant="contained" startIcon={<AddRounded />} onClick={() => openSource('new')}>{tx('Add MCP')}</Button>
  </Stack>
  return <Stack spacing={1} sx={managerPageSx}>
    {(sources.isLoading || tools.isLoading || profiles.isLoading || sources.error || tools.error || profiles.error) &&
      <Stack direction="row" alignItems="center" justifyContent="space-between" useFlexGap flexWrap="wrap" gap={1}>
        <Typography variant="h5" fontWeight={750}>{tx('Gateway')}</Typography>{gatewayActions}
      </Stack>}
    {notice && <Alert severity="success" onClose={() => setNotice('')}>{notice}</Alert>}
    {sources.isLoading || tools.isLoading || profiles.isLoading ? <Loading /> :
      sources.error || tools.error || profiles.error ?
        <ErrorNotice error={sources.error || tools.error || profiles.error} /> :
        <GatewaySourcesPanel key={initialFilter} actions={gatewayActions} sources={sources.data?.sources || []}
          tools={tools.data?.tools || []} expandedId={expandedId} onExpand={selectMcp}
          initialFilter={initialFilter} onHistory={openHistory} onActivity={id => setActivityScope({ source_id: id })}
          renderTools={(id, filter) => <GatewayToolMatrix
            key={id + ':' + filter + ':' + initialAccess}
            initialAccess={filter === 'review' ? 'review' :
              filter === 'ungranted' ? 'ungranted' : initialAccess}
            initialSourceId={id}
            tools={(tools.data?.tools || []).filter(value => value.source_id === id)}
            sources={(sources.data?.sources || []).filter(value => value.id === id)}
            profiles={profiles.data?.profiles || []}
            savingToolId={savingGrantId} onChangeGrant={saveGrant}
            onEdit={openTool} onBulkApplied={refreshData}
            onActivity={value => setActivityScope({ source_id: value.source_id, tool_id: value.id })} />}
          onEdit={openSource} onToggle={toggleSource} onDelete={deleteSource}
          onRefreshTools={refreshSourceTools} />}
    {activityScope && <ActivityDialog scope={activityScope} onClose={() => setActivityScope(null)} />}
    <Dialog open={settingsOpen} onClose={() => setSettingsOpen(false)} fullWidth maxWidth="xs">
      <DialogTitle>{tx('Gateway settings')}</DialogTitle>
      <DialogContent dividers>
        {settings.isLoading ? <Loading /> : settings.error ? <ErrorNotice error={settings.error} /> :
          <Stack spacing={1}>
            <FormControlLabel label={tx('MCP protocol debug')} control={<Switch
              checked={settings.data?.protocol_debug_enabled === true}
              disabled={!settings.data || saveSettings.isPending}
              onChange={(_, checked) => saveSettings.mutate({ protocol_debug_enabled: checked })} />} />
            <Typography variant="body2" color="text.secondary">
              {tx('Log public MCP protocol metadata to Gateway logs. Changes apply without restart. Disable after troubleshooting.')}
            </Typography>
            {saveSettings.error && <ErrorNotice error={saveSettings.error} />}
          </Stack>}
      </DialogContent>
      <DialogActions><Button onClick={() => setSettingsOpen(false)}>{tx('Close')}</Button></DialogActions>
    </Dialog>
    <Dialog open={profilesOpen} onClose={() => setProfilesOpen(false)} fullWidth maxWidth="md">
      <DialogTitle>{tx('Access profiles')}</DialogTitle>
      <DialogContent dividers><GatewayProfilesPanel onChanged={refreshData} /></DialogContent>
      <DialogActions>
        <Button onClick={() => setProfilesOpen(false)}>Close</Button>
      </DialogActions>
    </Dialog>
    <Drawer anchor="right" open={historyOpen} onClose={() => setHistoryOpen(false)}>
      <Box sx={{ width: { xs: '100vw', sm: 620 }, maxWidth: '100vw', p: 2.5 }}>
        <Stack direction="row" alignItems="center" justifyContent="space-between" sx={{ mb: 2 }}>
          <Box>
            <Typography variant="h6" fontWeight={750}>Change history</Typography>
            {historySource && <Typography variant="caption" color="text.secondary">
              MCP: {historySource}
            </Typography>}
          </Box>
          <Button onClick={() => setHistoryOpen(false)}>Close</Button>
        </Stack>
        {historySource && <Button size="small" onClick={() => setHistorySource(null)} sx={{ mb: 1.5 }}>
          Show all changes
        </Button>}
        {audit.isLoading ? <Loading /> : audit.error ? <ErrorNotice error={audit.error} /> :
          <Stack spacing={1}>
            {historyEvents.map((event: AuditEvent) => <Paper variant="outlined" key={event.id} sx={{ p: 1.5 }}>
              <Stack direction="row" justifyContent="space-between" gap={1}>
                <Typography variant="body2" fontWeight={700}>{event.action}</Typography>
                <Typography variant="caption" color="text.secondary">{event.at}</Typography>
              </Stack>
              <Typography variant="caption" sx={{ display: 'block', overflowWrap: 'anywhere' }}>
                {event.target}
              </Typography>
              <Box component="details" sx={{ mt: 0.5 }}>
                <Box component="summary" sx={{ cursor: 'pointer', fontSize: 12 }}>Details</Box>
                <Typography variant="caption" color="text.secondary">Session: {event.actor}</Typography>
                <Box component="pre" sx={{ fontSize: 11, overflow: 'auto', maxHeight: 300 }}>
                  {auditValue(event.before_json)}{String.fromCharCode(10) + '→' + String.fromCharCode(10)}
                  {auditValue(event.after_json)}
                </Box>
              </Box>
            </Paper>)}
            {historyEvents.length === 0 && <Typography color="text.secondary">No changes found.</Typography>}
          </Stack>}
      </Box>
    </Drawer>
    {source && <GatewaySourceDialog key={source === 'new' ? 'new' : source.id} source={source}
      onClose={() => setSource(null)} onSaved={message => { setSource(null); setNotice(message); refreshData() }} />}
    {tool && (tool.status === 'review' && !advancedTool ?
      <GatewayQuickApproval key={tool.id} tool={tool}
        sourceLabel={sources.data?.sources.find(value => value.id === tool.source_id)?.label || tool.source_id}
        profiles={profiles.data?.profiles || []} initialProfile={reviewProfile}
        onClose={() => { closeTool(); refreshData() }} onApplied={toolApproved}
        onOpenDetails={current => { toolUpdated(current, ''); setAdvancedTool(true) }} /> :
      <GatewayToolDetails key={tool.id} tool={tool} profiles={profiles.data?.profiles || []}
        onClose={closeTool} onUpdated={toolUpdated} onChangeGrant={saveGrant}
        onReview={profile => { setReviewProfile(profile ?? null); setAdvancedTool(false) }}
        onCreateVariant={value => { closeTool(); setVariant(value) }} />)}
    {variant && <GatewayVariantDialog key={variant.id} variant={variant}
      onClose={() => setVariant(null)} onSaved={message => { setVariant(null); setNotice(message); refreshData() }} />}
  </Stack>
}
