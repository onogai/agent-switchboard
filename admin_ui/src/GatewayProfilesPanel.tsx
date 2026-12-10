import { useState } from 'react'
import { useQuery } from '@tanstack/react-query'
import {
  Alert, Box, Button, Card, CardContent, Chip, CircularProgress,
  Dialog, DialogActions, DialogContent, DialogTitle, Stack, Switch,
  TextField, Typography,
} from '@mui/material'
import { adminApi, type GatewayProfile } from './adminApi'

type Props = { onChanged: () => void }

export function GatewayProfilesPanel({ onChanged }: Props) {
  const query = useQuery({ queryKey: ['gateway-profiles'], queryFn: adminApi.profiles })
  const [selected, setSelected] = useState<GatewayProfile | 'new' | null>(null)
  const [id, setId] = useState('')
  const [label, setLabel] = useState('')
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState('')
  const [notice, setNotice] = useState('')

  const open = (profile: GatewayProfile | 'new') => {
    setSelected(profile)
    setId(profile === 'new' ? '' : profile.id)
    setLabel(profile === 'new' ? '' : profile.label)
    setError('')
  }
  const update = async (callback: () => Promise<unknown>, message: string) => {
    setBusy(true); setError('')
    try {
      await callback()
      setSelected(null)
      setNotice(message)
      await query.refetch()
      onChanged()
    } catch (failure) {
      setError(failure instanceof Error ? failure.message : String(failure))
    } finally { setBusy(false) }
  }
  const save = () => { void update(
    () => selected === 'new' ? adminApi.createProfile({ id, label }) : adminApi.setProfile(id, { label }),
    'Profile saved.',
  ) }
  const toggle = (profile: GatewayProfile) => { void update(
    () => adminApi.setProfile(profile.id, { enabled: !profile.enabled }),
    'Endpoint configuration updated.',
  ) }
  const remove = (profile: GatewayProfile) => {
    if (!window.confirm('Delete profile ' + profile.id + ' and remove all of its tool grants?')) return
    void update(() => adminApi.deleteProfile(profile.id), 'Profile deleted.')
  }

  return <Stack spacing={2}>
    <Stack direction="row" justifyContent="space-between" alignItems="center" gap={1}>
      <Box>
        <Typography variant="h6" fontWeight={750}>MCP profiles</Typography>
        <Typography variant="body2" color="text.secondary">
          Profiles are named MCP endpoints. Their names do not enforce agent behavior.
        </Typography>
      </Box>
      <Button variant="contained" onClick={() => open('new')}>Add profile</Button>
    </Stack>
    {notice && <Alert severity="success" onClose={() => setNotice('')}>{notice}</Alert>}
    {error && !selected && <Alert severity="error">{error}</Alert>}
    {query.isLoading ? <CircularProgress /> : query.error ?
      <Alert severity="error">{String(query.error)}</Alert> :
      <Stack spacing={1}>
        {(query.data?.profiles || []).map(profile => <Card key={profile.id} variant="outlined">
          <CardContent sx={{ py: 1.5, '&:last-child': { pb: 1.5 } }}>
            <Stack direction={{ xs: 'column', sm: 'row' }} alignItems={{ sm: 'center' }} gap={2}>
              <Box sx={{ flex: 1, minWidth: 0 }}>
                <Stack direction="row" alignItems="center" gap={1}>
                  <Typography fontWeight={700}>{profile.label}</Typography>
                  <Chip label={profile.enabled ? 'On' : 'Off'} size="small"
                    color={profile.enabled ? 'success' : 'default'} variant="outlined" />
                </Stack>
                <Typography variant="caption" sx={{ display: 'block', fontFamily: 'monospace' }}>
                  /mcp/profiles/{profile.id}/
                </Typography>
                {['interactive', 'unattended'].includes(profile.id) && <Typography variant="caption" color="text.secondary">
                  Legacy endpoint /mcp/{profile.id}/ is also preserved
                </Typography>}
              </Box>
              <Stack direction="row" alignItems="center" gap={1}>
                <Button size="small" variant="outlined" onClick={() => open(profile)}>Rename</Button>
                {!['interactive', 'unattended'].includes(profile.id) &&
                  <Button color="error" size="small" onClick={() => remove(profile)}>Delete</Button>}
                <Switch size="small" checked={Boolean(profile.enabled)} disabled={busy}
                  onChange={() => toggle(profile)} inputProps={{ 'aria-label': 'Enable ' + profile.id }} />
              </Stack>
            </Stack>
            <Stack direction="row" gap={2} flexWrap="wrap" alignItems="center">
              <Box>
                <Typography component="span" variant="caption">Public OAuth</Typography>
                <Switch size="small" checked={profile.public_oauth_enabled} disabled={busy}
                  onChange={() => void update(() => adminApi.setProfile(profile.id,
                    { public_oauth_enabled: !profile.public_oauth_enabled }), 'OAuth access updated.')}
                  inputProps={{ 'aria-label': 'Public OAuth ' + profile.id }} />
              </Box>
              <Box>
                <Typography component="span" variant="caption">Private Bearer</Typography>
                <Switch size="small" checked={profile.private_token_enabled} disabled={busy}
                  onChange={() => void update(() => adminApi.setProfile(profile.id,
                    { private_token_enabled: !profile.private_token_enabled }), 'Private Bearer access updated.')}
                  inputProps={{ 'aria-label': 'Private Bearer ' + profile.id }} />
              </Box>
            </Stack>
          </CardContent>
        </Card>)}
      </Stack>}
    <Typography variant="caption" color="text.secondary">
      Profile URLs and identities remain stable when changing a display label.
      Any authenticated client able to access a profile endpoint receives its enabled tools.
    </Typography>
    <Dialog open={selected !== null} onClose={() => { if (!busy) setSelected(null) }} fullWidth maxWidth="xs">
      <DialogTitle>{selected === 'new' ? 'Add profile' : 'Rename profile'}</DialogTitle>
      <DialogContent>
        <Stack spacing={2} sx={{ pt: 1 }}>
          <TextField label="Endpoint ID" value={id} disabled={selected !== 'new'}
            helperText="Lowercase letters, numbers and hyphens; cannot be renamed later."
            onChange={event => setId(event.target.value)} />
          <TextField label="Display name" value={label} onChange={event => setLabel(event.target.value)} />
          {error && <Alert severity="error">{error}</Alert>}
        </Stack>
      </DialogContent>
      <DialogActions>
        <Button disabled={busy} onClick={() => setSelected(null)}>Cancel</Button>
        <Button variant="contained" disabled={busy || !label.trim() || !/^[a-z][a-z0-9-]{0,47}$/.test(id)}
          onClick={save}>{busy ? 'Saving…' : 'Save'}</Button>
      </DialogActions>
    </Dialog>
  </Stack>
}
