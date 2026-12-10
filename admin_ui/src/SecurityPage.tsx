import { useState } from 'react'
import { useQuery, useQueryClient } from '@tanstack/react-query'
import { Alert, Box, Button, Card, CardContent, Checkbox, FormControlLabel, Stack, TextField, Typography } from '@mui/material'
import { adminApi, clearAdminCsrf } from './adminApi'
import { ErrorNotice, Loading } from './AdminNotices'

function IngressPolicyPanel() {
  const query = useQuery({ queryKey: ['ingress-policy'], queryFn: adminApi.ingressPolicy })
  if (query.isPending) return <Loading />
  if (query.isError) return <ErrorNotice error={query.error} />
  if (!query.data) return null
  return <IngressPolicyForm settings={query.data} />
}

function IngressPolicyForm({ settings }: { settings: Awaited<ReturnType<typeof adminApi.ingressPolicy>> }) {
  const client = useQueryClient()
  const [https, setHttps] = useState(settings.policy.require_https)
  const [restrict, setRestrict] = useState(settings.policy.allowed_ips !== null)
  const [allowed, setAllowed] = useState((settings.policy.allowed_ips || []).join('\n'))
  const [trusted, setTrusted] = useState(settings.policy.trusted_proxies.join('\n'))
  const [configured, setConfigured] = useState(settings.configured)
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const lines = (value: string) => value.split(/[\s,]+/).filter(Boolean)
  const save = async (event: React.FormEvent) => {
    event.preventDefault()
    setBusy(true); setError(null); setSaved(false)
    try {
      const result = await adminApi.setIngressPolicy({
        require_https: https, allowed_ips: restrict ? lines(allowed) : null,
        trusted_proxies: lines(trusted),
      })
      setAllowed((result.policy.allowed_ips || []).join('\n'))
      setTrusted(result.policy.trusted_proxies.join('\n'))
      setConfigured(true)
      client.setQueryData(['ingress-policy'], result)
      setSaved(true)
    } catch (failure) { setError(failure) } finally { setBusy(false) }
  }
  return <Card><CardContent sx={{ p: 3 }}>
    <Typography variant="h6" fontWeight={700}>MCP access policy</Typography>
    <Typography color="text.secondary" sx={{ mb: 2 }}>Optional Core request restrictions. OAuth and Manager access are unchanged.</Typography>
    <Box component="form" onSubmit={save} sx={{ maxWidth: 600 }}>
      <Stack spacing={2}>
        <FormControlLabel control={<Checkbox checked={https} onChange={e => { setHttps(e.target.checked); setSaved(false) }} />} label="Require HTTPS for clients" />
        <Typography variant="body2" color="text.secondary">Requires HTTPS at the client-facing proxy or server. Does not enable TLS itself.</Typography>
        <FormControlLabel control={<Checkbox checked={restrict} onChange={e => { setRestrict(e.target.checked); setSaved(false) }} />} label="Restrict access by IP address" />
        {restrict && <TextField multiline minRows={3} label="Allowed client IP addresses / CIDR" value={allowed} onChange={e => { setAllowed(e.target.value); setSaved(false) }} required />}
        <TextField multiline minRows={2} label="Trusted proxy IP addresses / CIDR" value={trusted} onChange={e => { setTrusted(e.target.value); setSaved(false) }} helperText="Trust forwarding headers only from proxies you control. Empty means no trusted proxies." />
        {!configured && <Alert severity="info">Existing proxy settings remain active until the first save. Enter your proxy addresses before enabling restrictions.</Alert>}
        <Alert severity="info">Changes affect new Core requests immediately. Manager remains accessible for recovery.</Alert>
        <Button type="submit" variant="contained" disabled={busy || (restrict && !lines(allowed).length)}>Save access policy</Button>
        {saved && <Alert severity="success">Access policy saved.</Alert>}
        {error !== null && <ErrorNotice error={error} />}
      </Stack>
    </Box>
  </CardContent></Card>
}

function OAuthPanel() {
  const query = useQuery({ queryKey: ['oauth-settings'], queryFn: adminApi.oauthSettings })
  if (query.isPending) return <Loading />
  if (query.isError) return <ErrorNotice error={query.error} />
  return <OAuthForm settings={query.data} />
}

function OAuthForm({ settings }: { settings: Awaited<ReturnType<typeof adminApi.oauthSettings>> }) {
  const client = useQueryClient()
  const [origin, setOrigin] = useState(settings.public_origin)
  const [id, setId] = useState(settings.client_id)
  const [email, setEmail] = useState(settings.allowed_email)
  const [secret, setSecret] = useState('')
  const [busy, setBusy] = useState(false)
  const [saved, setSaved] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const save = async (event: React.FormEvent) => {
    event.preventDefault()
    setBusy(true); setError(null); setSaved(false)
    try {
      const result = await adminApi.setOAuth({ public_origin: origin, client_id: id,
        allowed_email: email, ...(secret ? { client_secret: secret } : {}) })
      setOrigin(result.public_origin); setId(result.client_id); setEmail(result.allowed_email)
      setSecret(''); client.setQueryData(['oauth-settings'], result); setSaved(true)
    } catch (failure) { setError(failure) } finally { setBusy(false) }
  }
  return <Card><CardContent sx={{ p: 3 }}>
    <Typography variant="h6" fontWeight={700}>Google OAuth</Typography>
    <Typography color="text.secondary" sx={{ mb: 2 }}>{settings.configured
      ? 'OAuth configuration saved in Registry.'
      : 'OAuth is not configured. Public MCP access is unavailable until configured and Core restarted.'}</Typography>
    <Box component="form" onSubmit={save} sx={{ maxWidth: 600 }}><Stack spacing={2}>
      <TextField label="Public origin" value={origin} onChange={e => setOrigin(e.target.value)} required />
      <TextField label="Google client ID" value={id} onChange={e => setId(e.target.value)} required />
      <TextField label="Allowed Google email" type="email" value={email} onChange={e => setEmail(e.target.value)} required />
      <TextField label="Google client secret" type="password" autoComplete="new-password" value={secret}
        onChange={e => setSecret(e.target.value)} required={!settings.configured}
        helperText={settings.client_secret_configured ? 'Leave blank to keep the stored secret.' : 'The secret is stored encrypted and never returned.'} />
      <Alert severity="info">Saved settings take effect after a Core restart (./switchboard restart-core on the host). Local validation does not verify Google login.</Alert>
      <Button type="submit" variant="contained" disabled={busy}>Save OAuth configuration</Button>
      {saved && <Alert severity="success">OAuth configuration saved. Restart Core to apply.</Alert>}
      {error !== null && <ErrorNotice error={error} />}
    </Stack></Box>
  </CardContent></Card>
}

export function SecurityPage({ pinRequired }: { pinRequired: boolean }) {
  const client = useQueryClient()
  const [current, setCurrent] = useState('')
  const [next, setNext] = useState('')
  const [repeat, setRepeat] = useState('')
  const [removing, setRemoving] = useState(false)
  const [confirmed, setConfirmed] = useState(false)
  const [busy, setBusy] = useState(false)
  const [error, setError] = useState<unknown>(null)
  const change = async (event: React.FormEvent) => {
    event.preventDefault()
    if (!removing && next !== repeat) { setError(new Error('New PIN and confirmation do not match.')); return }
    setBusy(true); setError(null)
    try {
      await adminApi.changePin(removing ? { current_pin: current, new_pin: null, confirm: confirmed }
        : { ...(pinRequired ? { current_pin: current } : {}), new_pin: next })
      clearAdminCsrf(); client.clear(); window.location.assign('/admin/')
    } catch (failure) { setError(failure) } finally { setBusy(false) }
  }
  const action = removing ? 'Remove PIN' : pinRequired ? 'Change PIN' : 'Set PIN'
  return <Stack spacing={3}>
    <Box><Typography variant="h4" fontWeight={750}>Security</Typography><Typography color="text.secondary">Optional PIN for all Infrastructure Admin modules.</Typography></Box>
    <Card><CardContent sx={{ p: 3 }}><Typography variant="h6" fontWeight={700}>{action}</Typography>
      <Typography color="text.secondary" sx={{ mb: 2 }}>{pinRequired
        ? 'Changing or removing the PIN invalidates previous sessions.'
        : 'PIN protection is disabled. Everyone who can reach Manager has administrative access.'}</Typography>
      <Box component="form" onSubmit={change} sx={{ maxWidth: 400 }}>
        <Stack spacing={2}>
          {pinRequired && <TextField label="Current PIN" type="password" value={current} onChange={e => setCurrent(e.target.value)} inputProps={{ maxLength: 6, inputMode: 'numeric', pattern: '[0-9]{6}' }} required />}
          {removing ? <FormControlLabel control={<Checkbox checked={confirmed} onChange={e => setConfirmed(e.target.checked)} />} label="I confirm that Manager will be accessible without a PIN." /> : <>
            <TextField label="New PIN" type="password" value={next} onChange={e => setNext(e.target.value)} inputProps={{ maxLength: 6, inputMode: 'numeric', pattern: '[0-9]{6}' }} required />
            <TextField label="Confirm new PIN" type="password" value={repeat} onChange={e => setRepeat(e.target.value)} inputProps={{ maxLength: 6, inputMode: 'numeric', pattern: '[0-9]{6}' }} required />
          </>}
          <Button type="submit" variant="contained" color={removing ? 'error' : 'primary'} disabled={busy || (pinRequired && current.length !== 6) || (removing ? !confirmed : next.length !== 6 || repeat.length !== 6)}>{action}</Button>
          {pinRequired && <Button type="button" disabled={busy} onClick={() => { setRemoving(!removing); setConfirmed(false); setError(null) }}>{removing ? 'Cancel removal' : 'Remove PIN protection'}</Button>}
        </Stack>
      </Box>{error !== null && <ErrorNotice error={error} />}
    </CardContent></Card>
    <OAuthPanel />
    <IngressPolicyPanel />
  </Stack>
}

