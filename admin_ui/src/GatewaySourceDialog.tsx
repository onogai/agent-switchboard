import { useState } from 'react'
import { Alert, Box, Button, Checkbox, Dialog, DialogActions, DialogContent, DialogTitle, FormControlLabel, MenuItem, Stack, TextField, Typography } from '@mui/material'
import { adminApi, type GatewaySource } from './adminApi'
import { ErrorNotice } from './AdminNotices'

type SourceForm = { kind: string; http_get_tools: string; id: string; label: string; url: string; enabled: boolean; auth_type: 'none' | 'bearer'; bearer_token: string; discovery_mode: 'direct' | 'catalog'; instructions_override: string | null; capability_description: string | null; trusted: boolean | null }

export function GatewaySourceDialog({ source, onClose, onSaved }: {
  source: GatewaySource | 'new'
  onClose: () => void
  onSaved: (notice: string) => void
}) {
  const [sourceForm, setSourceForm] = useState<SourceForm>(() => source === 'new'
      ? { kind: 'http', http_get_tools: '[]', id: '', label: '', url: '', enabled: true, auth_type: 'none', bearer_token: '', discovery_mode: 'direct', instructions_override: null, capability_description: null, trusted: null }
      : { kind: source.kind, http_get_tools: JSON.stringify(source.http_get_tools || [], null, 2), id: source.id, label: source.label, url: '', enabled: Boolean(source.enabled), auth_type: source.auth_type, bearer_token: '', discovery_mode: source.discovery_mode || 'direct', instructions_override: source.instructions_override ?? null, capability_description: source.capability_description ?? null, trusted: source.trusted ?? null })
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const saveSource = async () => {
    setBusy(true); setError(null)
    try {
      const updated = await adminApi.setSource(sourceForm.id, {
        enabled: sourceForm.enabled, auth_type: sourceForm.auth_type,
        ...(source === 'new' ? { kind: sourceForm.kind } : {}),
        ...(sourceForm.kind === 'http-get' ? { http_get_tools: JSON.parse(sourceForm.http_get_tools) } : {}),
        discovery_mode: sourceForm.discovery_mode, instructions_override: sourceForm.instructions_override,
        capability_description: sourceForm.capability_description, trusted: sourceForm.trusted,
        ...(sourceForm.label.trim() && (source === 'new' || (source?.kind === 'http' || source?.kind === 'http-get'))
          ? { label: sourceForm.label.trim() } : {}),
        ...(sourceForm.url.trim() ? { url: sourceForm.url.trim() } : {}),
        ...(sourceForm.auth_type === 'bearer' && sourceForm.bearer_token ? { bearer_token: sourceForm.bearer_token } : {}),
      })
      const discoveryRequested = source === 'new' || updated.revision !== source?.revision
      onSaved(discoveryRequested ? 'Upstream saved. Discovery requested.' : 'Upstream settings saved.')
    } catch (failure) { setError(failure) } finally { setBusy(false) }
  }
  return <Dialog open onClose={onClose} fullWidth maxWidth="sm">
      <DialogTitle>{source === 'new' ? 'Add upstream' : `Upstream ${sourceForm.id}`}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ pt: 1 }}>
          <TextField label="ID" value={sourceForm.id} disabled={source !== 'new'}
            onChange={e => setSourceForm({ ...sourceForm, id: e.target.value })} required
            helperText="Stable ID used by tools and grants. It cannot be renamed." />
          {source === 'new' && <TextField select label="Upstream type" value={sourceForm.kind}
            onChange={e => setSourceForm({ ...sourceForm, kind: e.target.value })}>
            <MenuItem value="http">MCP over HTTP</MenuItem>
            <MenuItem value="http-get">HTTP GET</MenuItem>
          </TextField>}
          <TextField label="Display name" value={sourceForm.label}
            disabled={Boolean(source && source !== 'new' && source.kind !== 'http' && source.kind !== 'http-get')}
            onChange={e => setSourceForm({ ...sourceForm, label: e.target.value })}
            inputProps={{ maxLength: 100 }}
            helperText="Optional for new MCPs (defaults to ID). Renaming does not affect tools or grants." />
          {source && source !== 'new' && <Alert severity="info">
            <strong>Current connection:</strong> {source.url || 'Built-in local MCP'}
            <Box component="span" sx={{ display: 'block', mt: 0.5 }}>
              Status: {source.enabled ? source.status : 'disabled'}. {source.kind === 'http-get' ? 'Connectivity is checked on actual calls.' : 'The URL path is hidden for security.'}
            </Box>
          </Alert>}
          <TextField label={sourceForm.kind === 'http-get' ? 'HTTPS origin' : source === 'new' ? 'Full endpoint URL' : 'New endpoint URL (optional)'}
            value={sourceForm.url} disabled={Boolean(source && source !== 'new' && source.kind !== 'http' && source.kind !== 'http-get')}
            onChange={e => setSourceForm({ ...sourceForm, url: e.target.value })}
            placeholder={source === 'new' ? (sourceForm.kind === 'http-get' ? 'https://api.open-meteo.com' : 'http://service:8000/mcp') : 'Leave blank to keep current value'}
            helperText={sourceForm.kind === 'http-get' ? 'HTTPS origin only; tool paths are declared below.' : source !== 'new' && source && source.kind !== 'http' && source.kind !== 'http-get'
              ? 'A local upstream has no configurable HTTP endpoint.'
              : 'To change the endpoint, enter the full URL including the /mcp path.'} />
          <Typography variant="body2" color="text.secondary">
            The saved URL is masked. When changing the host or protocol of an authenticated upstream, provide a new Bearer token.
          </Typography>
          {sourceForm.kind === 'http-get' && <TextField label="HTTP GET tools (JSON)" multiline minRows={8}
            value={sourceForm.http_get_tools}
            onChange={e => setSourceForm({ ...sourceForm, http_get_tools: e.target.value })}
            helperText="Array of declarations: name, description, path, input_schema, optional fixed_query and output_schema. Do not put credentials here." />}
          <TextField select label="Authentication" value={sourceForm.auth_type}
            disabled={Boolean(source && source !== 'new' && source.kind !== 'http' && source.kind !== 'http-get')}
            onChange={e => setSourceForm({ ...sourceForm, auth_type: e.target.value as SourceForm['auth_type'], bearer_token: '' })}>
            <MenuItem value="none">None</MenuItem>
            <MenuItem value="bearer">Bearer token</MenuItem>
          </TextField>
          {sourceForm.auth_type === 'bearer' && (
            <TextField label="Bearer token" type="password" autoComplete="new-password"
              value={sourceForm.bearer_token}
              onChange={e => setSourceForm({ ...sourceForm, bearer_token: e.target.value })}
              placeholder={source && source !== 'new' && source.auth_configured
                ? 'Leave blank to keep the current token' : 'Enter token'}
              helperText={source && source !== 'new' && source.auth_configured
                ? 'A token is configured. Its value is never returned by the API.'
                : 'The token will be stored encrypted in SQLite.'} />
          )}
          <TextField select label="Tool discovery" value={sourceForm.discovery_mode}
            onChange={e => setSourceForm({ ...sourceForm, discovery_mode: e.target.value as SourceForm['discovery_mode'] })}
            helperText="Catalog exposes search, execution (including read-only tools) and pinned tools. Grants are unchanged.">
            <MenuItem value="direct">Direct</MenuItem>
            <MenuItem value="catalog">Catalog</MenuItem>
          </TextField>
          <TextField select label="Contract trust" value={sourceForm.trusted === null ? 'default' : String(sourceForm.trusted)}
            onChange={e => setSourceForm({ ...sourceForm, trusted: e.target.value === 'default' ? null : e.target.value === 'true' })}
            helperText="Trusted upstreams own following contract schemas and safety hints. Approval and grants are unchanged.">
            <MenuItem value="default">Default (Untrusted)</MenuItem>
            <MenuItem value="false">Untrusted</MenuItem>
            <MenuItem value="true">Trusted</MenuItem>
          </TextField>
          <TextField label="Capability description" multiline minRows={2}
            value={sourceForm.capability_description ?? ''}
            onChange={e => setSourceForm({ ...sourceForm, capability_description: e.target.value || null })}
            inputProps={{ maxLength: 1000 }}
            helperText="What this MCP can do and when to use it. Leave blank for the standard description." />
          <TextField label="MCP instructions override" multiline minRows={2}
            value={sourceForm.instructions_override ?? ''}
            onChange={e => setSourceForm({ ...sourceForm, instructions_override: e.target.value })}
            helperText={sourceForm.instructions_override === null ? 'Using default instructions' : sourceForm.instructions_override === '' ? 'Instructions disabled' : 'Local override'}
            inputProps={{ maxLength: 20000 }} />
          <Stack direction="row" alignItems="center" justifyContent="space-between">
            <Typography variant="caption" color="text.secondary">Reset to default instructions</Typography>
            <Stack direction="row" spacing={1}>
              <Button size="small" disabled={sourceForm.instructions_override === ''}
                onClick={() => setSourceForm({ ...sourceForm, instructions_override: '' })}>Disable instructions</Button>
              <Button size="small" disabled={sourceForm.instructions_override === null}
                onClick={() => setSourceForm({ ...sourceForm, instructions_override: null })}>Reset</Button>
            </Stack>
          </Stack>
          {source && source !== 'new' && source.upstream_instructions &&
            <Box component="details"><summary>Original MCP instructions</summary>
              <Typography variant="body2" sx={{ whiteSpace: 'pre-wrap', overflowWrap: 'anywhere' }}>{source.upstream_instructions}</Typography>
            </Box>}
          <FormControlLabel control={<Checkbox checked={sourceForm.enabled}
            onChange={e => setSourceForm({ ...sourceForm, enabled: e.target.checked })} />} label="Enabled" />
          {error !== null && <ErrorNotice error={error} />}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button onClick={onClose}>Cancel</Button>
        <Button variant="contained" disabled={busy || !sourceForm.id || sourceForm.label.length > 100 ||
          (source !== 'new' && (source?.kind === 'http' || source?.kind === 'http-get') && !sourceForm.label.trim()) ||
          (source === 'new' && !sourceForm.url)
          || (sourceForm.auth_type === 'bearer' && !sourceForm.bearer_token
            && !(source && source !== 'new' && source.auth_configured))}
          onClick={saveSource}>Save</Button>
      </DialogActions>
    </Dialog>
}
