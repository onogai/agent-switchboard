import { tx } from './i18n'
import { languageTag } from './i18n'
import { useState, type MouseEvent, type ReactNode } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  Alert, Box, Button, ButtonBase, CircularProgress, Dialog, DialogActions,
  DialogContent, DialogTitle, IconButton, Menu, MenuItem, Paper, Stack,
  TextField, Tooltip, Typography,
} from '@mui/material'
import {
  ExtensionRounded, CableRounded, CheckCircleOutlineRounded, ErrorOutlineRounded, CancelOutlined,
  WarningAmberRounded, BlockRounded, KeyboardArrowDownRounded, KeyboardArrowRightRounded,
  RefreshRounded, SettingsOutlined, TimelineRounded, FilterListRounded, SearchRounded, ArrowUpwardRounded, ArrowDownwardRounded,
} from '@mui/icons-material'
import { adminApi, type GatewaySource, type GatewayTool, type SourceActivity } from './adminApi'
import { isRefreshBlocked, nextExpandedMcp, upstreamItems, visibleUpstreams, type UpstreamFilter, type UpstreamItem } from './upstreamPanelModel'

type Props = {
  actions: ReactNode
  sources: GatewaySource[]
  tools: GatewayTool[]
  expandedId: string | null
  onExpand: (id: string | null) => void
  renderTools: (sourceId: string, filter: UpstreamFilter) => ReactNode
  onHistory: (sourceId: string) => void
  onActivity: (sourceId: string) => void
  initialFilter?: UpstreamFilter
  onEdit: (source: GatewaySource) => void
  onToggle: (source: GatewaySource, enabled: boolean) => Promise<void>
  onDelete: (source: GatewaySource) => Promise<void>
  onRefreshTools: (source: GatewaySource) => Promise<void>
}

// Reuse the same Switchboard mark as the Manager header and browser favicon.
const switchboardMarkUrl = new URL('./switchboard-mark.svg', import.meta.url).href

function SourceIcon({ source }: { source: GatewaySource }) {
  if (source.id === 'switchboard') {
    return <Box component="img" src={switchboardMarkUrl} alt="" aria-hidden="true"
      sx={{ width: 24, height: 24, flexShrink: 0, borderRadius: 1 }} />
  }
  if (!source.addon) return <Box sx={{ width: 24, height: 24, flexShrink: 0, display: 'grid', placeItems: 'center', color: 'text.secondary' }}><CableRounded fontSize="small" /></Box>
  return <Tooltip title={`Managed add-on: ${source.addon.name}`}>
    <Box sx={{ display: 'flex', alignItems: 'center', flexShrink: 0, color: 'text.secondary' }}>
      {source.addon.icon
        ? <Box component="img" src={source.addon.icon} alt="" aria-hidden="true"
            sx={{ width: 24, height: 24, display: 'block', borderRadius: 1 }} />
        : <ExtensionRounded sx={{ fontSize: 22 }} />}
    </Box>
  </Tooltip>
}

function checkedAt(value: string | null | undefined): string {
  if (!value) return 'not checked yet'
  const timestamp = Date.parse(value)
  if (!Number.isFinite(timestamp)) return 'unknown time'
  return new Intl.DateTimeFormat(languageTag(), { day: '2-digit', month: '2-digit', hour: '2-digit', minute: '2-digit' })
    .format(new Date(timestamp))
}


// Fixed desktop activity/action columns; only the source name absorbs spare width.
const rowColumns = { xs: 'minmax(0, 1fr) auto', md: 'minmax(0, 1fr) 510px 116px' }
const activityColumns = { xs: 'minmax(0, 1fr) minmax(0, 1fr)', sm: '104px 190px minmax(0, 1fr)', md: '112px 200px minmax(0, 1fr)' }

function payloadSize(bytes: number | undefined): string {
  if (bytes === undefined) return '—'
  const units = ['B', 'KiB', 'MiB', 'GiB', 'TiB']
  let size = bytes
  let unit = 0
  while (size >= 1024 && unit < units.length - 1) {
    size /= 1024
    unit++
  }
  return size.toLocaleString(languageTag(), { maximumFractionDigits: unit ? 1 : 0 }) + ' ' + units[unit]
}

function relativeCall(value: string): string {
  const minutes = Math.max(0, Math.floor((Date.now() - Date.parse(value)) / 60000))
  if (!Number.isFinite(minutes)) return '—'
  const relative = new Intl.RelativeTimeFormat(languageTag(), { numeric: 'auto' })
  if (minutes < 60) return relative.format(-minutes, 'minute')
  if (minutes < 1440) return relative.format(-Math.floor(minutes / 60), 'hour')
  return relative.format(-Math.floor(minutes / 1440), 'day')
}

function SourceRow({ item, activity, activityUnavailable, expanded, busy, refreshing, onExpand, onMenu, onRefreshTools, onActivity, children }: {
  item: UpstreamItem
  activity?: SourceActivity
  activityUnavailable: boolean
  expanded: boolean
  busy: boolean
  refreshing: boolean
  onExpand: () => void
  onMenu: (event: MouseEvent<HTMLElement>) => void
  onRefreshTools: () => void
  onActivity: () => void
  children: ReactNode
}) {
  const source = item.source
  const cooldown = isRefreshBlocked(source)
  const healthDetail = [source.enabled ? tx('Last connectivity check') + ': ' + tx(source.status) : tx('Disabled'),
    checkedAt(source.checked_at), source.error,
    source.retry_after ? 'Retry after ' + checkedAt(source.retry_after) : null,
    tx('Not live monitoring')].filter(Boolean).join(' · ')
  const type = source.kind === 'control' ? 'Built-in' : source.kind === 'http-get' ? 'HTTP GET' : source.addon ? 'Add-on' : 'External'
  const count = activity?.calls_today
  const requestBytes = activity?.request_bytes_today
  const responseBytes = activity?.response_bytes_today
  const last = activity?.last_call_at
  const lastStatus = activity?.last_status
  const lastTitle = last ? new Date(last).toLocaleString(languageTag()) + ' · ' +
    tx(lastStatus === 'success' ? 'Success' : lastStatus === 'cancelled' ? 'Cancelled' : 'Error') +
    (activity?.last_error_kind ? ' · ' + activity.last_error_kind : '') :
    tx(activityUnavailable ? 'Activity unavailable' : activity ? 'No recorded calls in the last 30 days' : 'Loading activity')
  const countTitle = activity ? tx('{success} successful · {errors} errors / cancelled', {
    success: activity.calls_today - activity.errors_today, errors: activity.errors_today,
  }) : tx(activityUnavailable ? 'Activity unavailable' : 'Loading activity')
  return <Box sx={{ borderBottom: 1, borderColor: 'divider', '&:last-child': { borderBottom: 0 } }}>
    <Box sx={{
      display: 'grid', alignItems: 'center', minWidth: 0, gridTemplateColumns: rowColumns,
      minHeight: { md: 46 }, bgcolor: expanded ? 'action.selected' : 'background.paper',
      '&:hover': { bgcolor: 'action.hover' },
    }}>
      <ButtonBase onClick={onExpand} aria-expanded={expanded} aria-label={`${expanded ? 'Collapse' : 'Expand'} ${source.id}`}
        sx={{ minWidth: 0, alignSelf: 'stretch', gridColumn: { xs: '1 / -1', md: 1 },
          textAlign: 'left', justifyContent: 'flex-start',
          px: { xs: 1, md: 2 }, py: { xs: 1, md: 0.375 }, gap: { xs: 0.75, md: 1.25 } }}>
        {expanded ? <KeyboardArrowDownRounded color="action" sx={{ flexShrink: 0 }} /> : <KeyboardArrowRightRounded color="action" sx={{ flexShrink: 0 }} />}
        <SourceIcon source={source} />
        <Box sx={{ minWidth: 0, flex: 1 }}>
          <Stack direction="row" alignItems="center" gap={0.75}>
            <Typography fontWeight={700} variant="body2" sx={{ lineHeight: { md: 1.35 }, minWidth: 0, overflowWrap: 'anywhere' }}>{source.label || source.id}</Typography>
            {(!source.enabled || source.status !== 'online') && <Tooltip title={healthDetail}>
              <Box component="span" sx={{ display: 'inline-flex', flexShrink: 0 }}>
                {!source.enabled ? <BlockRounded color="action" sx={{ fontSize: 17 }} /> :
                  <WarningAmberRounded color="warning" sx={{ fontSize: 17 }} />}
              </Box>
            </Tooltip>}
          </Stack>
          <Stack direction="row" useFlexGap flexWrap="wrap" gap={0.75} alignItems="baseline">
            <Typography variant="caption" color="text.secondary" sx={{ lineHeight: { md: 1.3 } }}>{tx(type)} · {item.total} {tx('tools')}</Typography>
            {source.discovery_mode === 'catalog' && <Typography variant="caption" color="text.secondary">Catalog</Typography>}
            {Object.entries(source.catalog_sizes || {}).map(([profile, size]) =>
              <Typography key={profile} variant="caption" color="text.secondary"
                title="Sum of serialized MCP tool contract UTF-8 bytes">
                {profile}: {payloadSize(size.bytes)} ({size.tools})
              </Typography>)}
            {!source.enabled && <Typography variant="caption" color="text.secondary">{tx('Disabled')}</Typography>}
            {item.review > 0 && <Typography variant="caption" color="warning.dark">{item.review} {tx('review')}</Typography>}
            {item.ungranted > 0 && <Typography variant="caption" color="warning.dark">{item.ungranted} {tx('without grants')}</Typography>}
          </Stack>
        </Box>
      </ButtonBase>
      <Box sx={{ display: 'grid', gridTemplateColumns: activityColumns, minWidth: 0, alignItems: 'center',
        gridColumn: { xs: 1, md: 2 }, pl: { xs: 1.5, md: 0 }, pb: { xs: 0.75, md: 0 }, gap: 0.5 }}>
        <Tooltip title={countTitle}>
          <ButtonBase onClick={onActivity} aria-label={tx('Calls today') + ': ' + source.id}
            sx={{ justifyContent: 'flex-start', textAlign: 'left', borderRadius: 1, py: 0.5, minWidth: 0 }}>
            <Typography component="span" variant="body2" fontWeight={600} color={count ? 'text.primary' : 'text.secondary'} sx={{ fontVariantNumeric: 'tabular-nums' }}>
              {count === undefined ? '—' : count.toLocaleString(languageTag())}
            </Typography>
            <Typography component="span" variant="caption" color="text.secondary" sx={{ ml: 0.5, display: { md: 'none' } }}>{tx('Calls today')}</Typography>
          </ButtonBase>
        </Tooltip>
        <Tooltip title={requestBytes === undefined || responseBytes === undefined
          ? tx(activityUnavailable ? 'Activity unavailable' : 'Loading activity')
          : tx('Approximate JSON sizes today: requests {request} B · responses {response} B', {
            request: requestBytes.toLocaleString(languageTag()), response: responseBytes.toLocaleString(languageTag()),
          })}>
          <ButtonBase onClick={onActivity}
            aria-label={tx('Data today (requests / responses)') + ': ' + source.id + ' · ' + payloadSize(requestBytes) + ' / ' + payloadSize(responseBytes)}
            sx={{ justifyContent: 'flex-start', textAlign: 'left', borderRadius: 1, py: 0.5, minWidth: 0,
              display: 'grid', gridTemplateColumns: { xs: 'minmax(0, 1fr)', md: 'repeat(2, minmax(0, 1fr))' },
              gap: { xs: 0.25, md: 0.75 } }}>
            {[
              { bytes: requestBytes, Icon: ArrowUpwardRounded },
              { bytes: responseBytes, Icon: ArrowDownwardRounded },
            ].map(({ bytes, Icon }, index) =>
              <Box key={index} sx={{ display: 'flex', alignItems: 'center', gap: 0.25, minWidth: 0 }}>
                <Icon aria-hidden="true" sx={{ fontSize: 14, color: 'text.secondary', flexShrink: 0 }} />
                <Typography component="span" variant="body2" fontWeight={500} color={bytes ? 'text.primary' : 'text.secondary'}
                  sx={{ fontVariantNumeric: 'tabular-nums', overflowWrap: 'anywhere' }}>{payloadSize(bytes)}</Typography>
              </Box>)}
          </ButtonBase>
        </Tooltip>
        <Tooltip title={lastTitle}>
          <ButtonBase onClick={onActivity} aria-label={tx('Last call') + ': ' + source.id}
            sx={{ justifyContent: 'flex-start', textAlign: 'left', borderRadius: 1, py: 0.5, gap: 0.75, minWidth: 0, gridColumn: { xs: '1 / -1', sm: 'auto' } }}>
            {lastStatus === 'success' ? <CheckCircleOutlineRounded color="success" sx={{ fontSize: 17, flexShrink: 0 }} /> :
              lastStatus === 'error' ? <ErrorOutlineRounded color="error" sx={{ fontSize: 17, flexShrink: 0 }} /> :
              lastStatus === 'cancelled' ? <CancelOutlined color="action" sx={{ fontSize: 17, flexShrink: 0 }} /> : null}
            <Typography variant="body2" color="text.secondary" sx={{ overflowWrap: 'anywhere' }}>{last ? relativeCall(last) : '—'}</Typography>
          </ButtonBase>
        </Tooltip>
      </Box>
      <Stack direction="row" alignItems="center" sx={{ gridColumn: { xs: 2, md: 3 }, justifySelf: 'end', pr: { xs: 0.5, md: 1.25 }, pb: { xs: 0.5, md: 0 }, '& .MuiIconButton-root': { minWidth: { xs: 40, md: 32 }, minHeight: { xs: 40, md: 32 } } }}>
    <Tooltip title={source.kind === 'http-get' ? 'Refresh local HTTP GET tool declarations' : cooldown ? healthDetail : 'Reconnect and refresh tool catalog (sends upstream requests)'}>
        <span>
          <IconButton size="small" disabled={busy || cooldown}
            aria-label={`Refresh tools ${source.id}`} onClick={onRefreshTools}>
            {refreshing ? <CircularProgress size={18} /> : <RefreshRounded fontSize="small" />}
          </IconButton>
        </span>
      </Tooltip>
      <Tooltip title="Activity">
        <IconButton size="small" aria-label={tx('Activity') + ': ' + source.id} onClick={onActivity}>
          <TimelineRounded fontSize="small" />
        </IconButton>
      </Tooltip>
      <Tooltip title="MCP settings and actions">
        <span>
          <IconButton size="small" disabled={busy} aria-label={`Settings for ${source.id}`}
            onClick={onMenu}>
            <SettingsOutlined fontSize="small" />
          </IconButton>
        </span>
      </Tooltip>
      </Stack>
    </Box>
    {expanded && <Box sx={{ minWidth: 0, px: { xs: 1, sm: 2 }, pt: 1, pb: 1.5, bgcolor: 'background.default' }}>
      {children}
    </Box>}
  </Box>
}

export function GatewaySourcesPanel({ actions, sources, tools, expandedId, onExpand, renderTools, onHistory, onActivity, initialFilter = 'all', onEdit, onToggle, onDelete, onRefreshTools }: Props) {
  const [search, setSearch] = useState('')
  const [filter, setFilter] = useState<UpstreamFilter>(initialFilter)
  const [filterAnchor, setFilterAnchor] = useState<HTMLElement | null>(null)
  const [target, setTarget] = useState<UpstreamItem | null>(null)
  const [deleteTarget, setDeleteTarget] = useState<UpstreamItem | null>(null)
  const [menuAnchor, setMenuAnchor] = useState<HTMLElement | null>(null)
  const [menuTarget, setMenuTarget] = useState<UpstreamItem | null>(null)
  const [saving, setSaving] = useState(false)
  const [running, setRunning] = useState<string | null>(null)
  const [error, setError] = useState('')
  const activity = useQuery({ queryKey: ['gateway-source-activity'], queryFn: adminApi.sourceActivity,
    refetchInterval: 60_000, refetchIntervalInBackground: false, staleTime: 30_000 })
  const activityBySource = new Map(activity.data?.sources.map(row => [row.source_id, row]) || [])
  const items = upstreamItems(sources, tools)
  const visible = visibleUpstreams(items, search, filter)
  const disabled = items.filter(item => !item.source.enabled).length
  const attention = items.filter(item => item.requiresAttention).length

  const changeEnabled = async () => {
    if (!target || saving) return
    setSaving(true); setError('')
    try {
      await onToggle(target.source, !target.source.enabled)
      setTarget(null)
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not change upstream state')
    } finally {
      setSaving(false)
    }
  }

  const remove = async () => {
    if (!deleteTarget || saving) return
    setSaving(true); setError('')
    try {
      await onDelete(deleteTarget.source)
      setDeleteTarget(null)
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not delete upstream')
    } finally {
      setSaving(false)
    }
  }

  const refreshTools = async (item: UpstreamItem) => {
    if (running || saving || isRefreshBlocked(item.source)) return
    setRunning(item.source.id); setError('')
    try {
      await onRefreshTools(item.source)
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : 'Could not refresh MCP tools')
    } finally {
      setRunning(null)
    }
  }


  const closeMenu = () => {
    setMenuAnchor(null)
    setMenuTarget(null)
  }
  const filters: { value: UpstreamFilter; label: string }[] = [
    { value: 'all', label: 'All connections' },
    { value: 'attention', label: 'Needs attention' },
    { value: 'review', label: 'Contracts in review' },
    { value: 'ungranted', label: 'Tools without grants' },
    { value: 'online', label: 'Last seen OK' },
    { value: 'disabled', label: 'Disabled' },
  ]
  const activeFilter = filters.find(option => option.value === filter)
  const totalLabel = visible.length === items.length ? `${items.length} MCPs` : `${visible.length} / ${items.length} MCPs`
  return <Stack spacing={1}>
    <Box sx={{ display: 'grid', alignItems: 'center', gap: 1, minWidth: 0,
      gridTemplateColumns: { xs: 'minmax(0, 1fr) auto', md: 'auto minmax(0, 1fr) auto' },
      gridTemplateAreas: { xs: '"title actions" "search search"', md: '"title search actions"' },
      '@media (max-width: 420px)': { gridTemplateColumns: '1fr', gridTemplateAreas: '"title" "actions" "search"' },
    }}>
      <Stack direction="row" alignItems="baseline" useFlexGap flexWrap="wrap" gap={1} sx={{ gridArea: 'title', minWidth: 0 }}>
        <Typography variant="h5" fontWeight={750}>{tx('Gateway')}</Typography>
        <Tooltip title={[attention ? `${attention} ${tx('Needs attention')}` : '', disabled ? `${disabled} ${tx('Disabled')}` : ''].filter(Boolean).join(' · ')}>
          <Typography variant="caption" color={attention ? 'warning.dark' : 'text.secondary'} sx={{ whiteSpace: 'nowrap' }}>{totalLabel}</Typography>
        </Tooltip>
      </Stack>
      <Stack direction="row" alignItems="center" useFlexGap gap={0.75} flexWrap="wrap"
        sx={{ gridArea: 'search', minWidth: 0, ml: { md: 2 } }}>
        <TextField size="small" placeholder={tx('Search MCPs or tools')} inputProps={{ 'aria-label': tx('Search MCPs or tools') }}
          value={search} onChange={event => setSearch(event.target.value)}
          InputProps={{ startAdornment: <SearchRounded fontSize="small" color="action" sx={{ mr: 0.75 }} /> }}
          sx={{ minWidth: 0, flex: '1 1 160px', maxWidth: { md: 300 }, '& .MuiInputBase-root': { height: { xs: 40, md: 34 } } }} />
        <Button size="small" variant={filter === 'all' ? 'outlined' : 'contained'} startIcon={<FilterListRounded />}
          aria-haspopup="menu" aria-expanded={Boolean(filterAnchor)}
          onClick={event => setFilterAnchor(event.currentTarget)}
          sx={{ minHeight: { xs: 40, md: 34 }, maxWidth: '100%', whiteSpace: 'normal' }}>
          {filter === 'all' ? tx('Filters') : tx(activeFilter?.label || 'Filters')}
        </Button>
        <Menu anchorEl={filterAnchor} open={Boolean(filterAnchor)} onClose={() => setFilterAnchor(null)}>
          {filters.map(option => <MenuItem key={option.value} selected={filter === option.value}
            onClick={() => { setFilter(option.value); setFilterAnchor(null) }}>{tx(option.label)}</MenuItem>)}
        </Menu>
      </Stack>
      <Box sx={{ gridArea: 'actions', justifySelf: { xs: 'start', sm: 'end' }, minWidth: 0 }}>{actions}</Box>
    </Box>

    {error && !target && <Alert severity="error" onClose={() => setError('')}>{error}</Alert>}
    {activity.isError && <Typography variant="caption" color="text.secondary">{tx('Activity unavailable; last loaded values may be stale.')}</Typography>}
    <Paper variant="outlined" sx={{ overflow: 'hidden', bgcolor: 'background.paper' }}>
      <Box sx={{ display: { xs: 'none', md: 'grid' }, gridTemplateColumns: rowColumns, alignItems: 'center',
        bgcolor: 'action.hover', borderBottom: 1, borderColor: 'divider', py: 0.5 }}>
        <Typography variant="caption" color="text.secondary" fontWeight={600} sx={{ pl: 2 }}>{tx('MCP connection')}</Typography>
        <Box sx={{ display: 'grid', gridTemplateColumns: activityColumns, gap: 0.5 }}>
          <Typography variant="caption" color="text.secondary" fontWeight={600}>{tx('Calls today')}</Typography>
          <Typography variant="caption" color="text.secondary" fontWeight={600}>{tx('Data today (requests / responses)')}</Typography>
          <Typography variant="caption" color="text.secondary" fontWeight={600}>{tx('Last call')}</Typography>
        </Box>
        <Typography variant="caption" color="text.secondary" fontWeight={600} textAlign="center">{tx('Actions')}</Typography>
      </Box>
      {visible.map(item => <SourceRow key={item.source.id} item={item}
        activity={activityBySource.get(item.source.id)} activityUnavailable={activity.isError}
        expanded={expandedId === item.source.id}
        busy={saving || Boolean(running)}
        refreshing={running === item.source.id}
        onExpand={() => onExpand(nextExpandedMcp(expandedId, item.source.id))}
        onMenu={event => { setMenuAnchor(event.currentTarget); setMenuTarget(item) }}
        onActivity={() => onActivity(item.source.id)}
        onRefreshTools={() => { void refreshTools(item) }}>
        {expandedId === item.source.id ? renderTools(item.source.id, filter) : null}
      </SourceRow>)}
      {visible.length === 0 && <Box sx={{ p: 3, textAlign: 'center' }}>
        <Typography variant="body2">No MCP connections match these filters.</Typography>
        <Button size="small" onClick={() => { setSearch(''); setFilter('all') }}>Clear filters</Button>
      </Box>}
    </Paper>

    <Menu anchorEl={menuAnchor} open={Boolean(menuAnchor)} onClose={closeMenu}>
      <MenuItem onClick={() => { if (menuTarget) onEdit(menuTarget.source); closeMenu() }}>Configure MCP</MenuItem>
      <MenuItem onClick={() => {
        if (menuTarget) { setError(''); setTarget(menuTarget) }
        closeMenu()
      }}>{menuTarget?.source.enabled ? 'Disable MCP' : 'Enable MCP'}</MenuItem>
      <MenuItem onClick={() => { if (menuTarget) onHistory(menuTarget.source.id); closeMenu() }}>
        Change history
      </MenuItem>
      {(menuTarget?.source.kind === 'http' || menuTarget?.source.kind === 'http-get') && <MenuItem sx={{ color: 'error.main' }} onClick={() => {
        if (menuTarget) { setError(''); setDeleteTarget(menuTarget) }
        closeMenu()
      }}>Remove MCP</MenuItem>}
    </Menu>

    <Dialog open={Boolean(target)} maxWidth="xs" fullWidth onClose={() => { if (!saving) setTarget(null) }}>
      <DialogTitle>{target?.source.enabled ? 'Disable MCP?' : 'Enable MCP?'}</DialogTitle>
      <DialogContent>
        {target && <Stack spacing={1.5} sx={{ pt: 1 }}>
          <Typography fontWeight={700}>{target.source.id}</Typography>
          <Typography variant="body2">
            {target.source.enabled
              ? `Access to all ${target.total} tools from this upstream will be suspended; grants are retained.`
              : `After enabling, ${target.active} approved tools can run according to existing grants.`}
          </Typography>
          <Alert severity="info">Contracts and grants are retained. The change is recorded in the Gateway audit log.</Alert>
          {error && <Alert severity="error">{error}</Alert>}
        </Stack>}
      </DialogContent>
      <DialogActions>
        <Button disabled={saving} onClick={() => setTarget(null)}>Cancel</Button>
        <Button variant="contained" color={target?.source.enabled ? 'warning' : 'primary'}
          disabled={saving} onClick={() => { void changeEnabled() }}>
          {saving ? 'Saving…' : target?.source.enabled ? 'Disable' : 'Enable'}
        </Button>
      </DialogActions>
    </Dialog>
    <Dialog open={Boolean(deleteTarget)} maxWidth="xs" fullWidth
      onClose={() => { if (!saving) setDeleteTarget(null) }}>
      <DialogTitle>Remove upstream MCP?</DialogTitle>
      <DialogContent>
        {deleteTarget && <Stack spacing={1.5} sx={{ pt: 1 }}>
          <Typography fontWeight={700}>{deleteTarget.source.label || deleteTarget.source.id}</Typography>
          <Typography variant="body2">
            This permanently removes the Gateway registration, its {deleteTarget.total} tools,
            any restricted variants and all their profile grants.
          </Typography>
          <Alert severity="warning">
            This cannot be undone. The external MCP server or Docker container is not stopped or deleted.
          </Alert>
          {error && <Alert severity="error">{error}</Alert>}
        </Stack>}
      </DialogContent>
      <DialogActions>
        <Button disabled={saving} onClick={() => setDeleteTarget(null)}>Cancel</Button>
        <Button variant="contained" color="error" disabled={saving}
          onClick={() => { void remove() }}>
          {saving ? 'Removing…' : 'Remove MCP'}
        </Button>
      </DialogActions>
    </Dialog>
  </Stack>
}
